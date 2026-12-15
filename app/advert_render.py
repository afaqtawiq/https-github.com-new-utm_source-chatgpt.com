"""Bounded local montage. Remote media is downloaded separately; FFmpeg is file-only."""
import io
import json
import math
from pathlib import Path
import random
import re
import shutil
import struct
import subprocess
import tempfile
import wave

import httpx
from PIL import Image, ImageDraw, ImageFont, features

from app.advert_spec import BRAND, TAGLINE
from app.media_fal import MediaError, asset_url

MAX_EXPORT = 14 * 1024 * 1024
# DejaVu includes Arabic shaping and the punctuation in the brand service list.
# Noto Sans Arabic alone lacks some general punctuation glyphs on Debian.
FONT_PATHS = ('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
              '/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf')
SIZES = {'9:16': (1080, 1920), '16:9': (1920, 1080)}
NAVY = (9, 28, 43)
GOLD = (235, 193, 103)


def prerequisites():
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe') or not features.check('raqm'):
        raise MediaError('محرك المونتاج العربي غير جاهز على الخادم. لم يبدأ الإنتاج المدفوع.')
    if not any(Path(p).is_file() for p in FONT_PATHS):
        raise MediaError('خط العرض العربي غير متاح. لم يبدأ الإنتاج.')


def font(size):
    return ImageFont.truetype(next(p for p in FONT_PATHS if Path(p).is_file()), size,
                              layout_engine=ImageFont.Layout.RAQM)


def text(draw, value, x, y, width, size=64, fill='white'):
    for point in range(size, 23, -2):
        face = font(point)
        if draw.textbbox((0, 0), value, font=face, direction='rtl', language='ar')[2] <= width:
            draw.text((x, y), value, font=face, fill=fill, anchor='mm', direction='rtl', language='ar')
            return
    raise MediaError('النص أطول من مساحة العرض؛ اختصر نص الشاشة.')


def normalized_logo(raw):
    if len(raw) > 2 * 1024 * 1024:
        raise MediaError('حجم الشعار الأقصى 2 ميغابايت.')
    try:
        with Image.open(io.BytesIO(raw)) as source:
            if source.format not in ('PNG', 'JPEG', 'WEBP') or source.width * source.height > 16000000:
                raise ValueError()
            image = source.convert('RGBA')
            image.thumbnail((900, 500))
            out = io.BytesIO()
            image.save(out, 'PNG')
            return out.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise MediaError('ارفع ملف شعار PNG أو JPEG أو WebP صالحًا.') from None


def card(ratio, scene, *, end=False, logo=None, preview=False):
    w, h = SIZES[ratio]
    image = Image.new('RGBA', (w, h), (*NAVY, 255) if end else (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    margin = 100 if ratio == '9:16' else 140
    if end:
        draw.rectangle((margin, int(h * .24), w-margin, int(h*.24)+4), fill=GOLD)
        if logo:
            with Image.open(io.BytesIO(logo)) as original:
                mark = original.convert('RGBA')
                mark.thumbnail((int(w*.36), int(h*.18)))
                image.alpha_composite(mark, ((w-mark.width)//2, int(h*.27)))
        text(draw, BRAND, w//2, int(h*.50), w-2*margin, 100, GOLD)
        text(draw, 'التخليص الجمركي · النقل · الشحن', w//2, int(h*.59), w-2*margin, 48)
        text(draw, 'التخزين · خدمات الباب إلى الباب', w//2, int(h*.65), w-2*margin, 48)
        text(draw, TAGLINE, w//2, int(h*.74), w-2*margin, 52)
        text(draw, scene['text'], w//2, int(h*.84), w-2*margin, 50, GOLD)
    else:
        top = 120 if ratio == '9:16' else 65
        draw.rounded_rectangle((margin-28, top-44, w-margin+28, top+52), radius=20, fill=(*NAVY, 215))
        text(draw, BRAND, w//2, top, w-2*margin, 48, GOLD)
        if logo:
            with Image.open(io.BytesIO(logo)) as original:
                mark = original.convert('RGBA')
                mark.thumbnail((150, 75))
                image.alpha_composite(mark, (margin, top+65))
        center = int(h*.77) if ratio == '9:16' else int(h*.80)
        draw.rounded_rectangle((margin-28, center-80, w-margin+28, center+85), radius=24, fill=(*NAVY, 228))
        draw.rectangle((margin, center-55, margin+100, center-51), fill=GOLD)
        text(draw, scene['text'], w//2, center+10, w-2*margin, 66)
    if preview:
        text(draw, 'معاينة النص والهوية', w//2, h-60, w-2*margin, 32, GOLD)
    out = io.BytesIO()
    image.save(out, 'PNG')
    return out.getvalue()


def narration_captions(voice, duration):
    """Approximate phrase timing from the actual audio duration (not word-level alignment)."""
    words = re.sub(r'[\u064b-\u0652\u0670]', '', str(voice or '')).split()
    if not words or duration < .3:
        return []
    count = max(1, min(math.ceil(len(words)/5), int(duration/1.05) or 1))
    groups = [' '.join(words[i*len(words)//count:(i+1)*len(words)//count]) for i in range(count)]
    return [(group, i*duration/count, (i+1)*duration/count) for i, group in enumerate(groups)]


def subtitle_image(ratio, phrase):
    """Compact high-contrast Arabic phrase with shaped glyphs, inside social safe margins."""
    w, h = SIZES[ratio]
    width, height = int(w*.76), 110 if ratio == '9:16' else 90
    image = Image.new('RGBA', (width, height))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, width-1, height-1), radius=22, fill=(*NAVY, 225))
    text(draw, phrase, width//2, height//2, width-44, 46 if ratio == '9:16' else 40)
    out = io.BytesIO()
    image.save(out, 'PNG')
    return out.getvalue()


def command(args, timeout=240):
    try:
        return subprocess.run(args, check=True, capture_output=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        # Avoid raw provider URLs, user text and local paths leaking through ffmpeg stderr.
        raise MediaError('تعذر إكمال المونتاج. حُفظت نتائج التوليد ويمكن إعادة المونتاج دون توليد مدفوع.') from None


def probe(path):
    return json.loads(command(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe',
        '-show_streams', '-show_format', '-of', 'json', str(path)], 25))


def download(url, stage, path):
    url = asset_url(url, stage)
    limit = 12*1024*1024 if stage == 'voice' else 48*1024*1024
    try:
        with httpx.Client(timeout=httpx.Timeout(60, connect=15), follow_redirects=False) as client:
            with client.stream('GET', url) as response:
                if response.status_code != 200:
                    raise MediaError('تعذر تنزيل وسيط الإنتاج؛ لم يُكرر التوليد.')
                count = 0
                with open(path, 'wb') as output:
                    for chunk in response.iter_bytes(65536):
                        count += len(chunk)
                        if count > limit:
                            raise MediaError('حجم وسيط الإنتاج أكبر من حد المونتاج.')
                        output.write(chunk)
                if count < 100:
                    raise MediaError('ملف الإنتاج فارغ أو غير صالح.')
    except httpx.HTTPError:
        raise MediaError('تعذر تنزيل وسيط الإنتاج. يمكن إعادة المونتاج دون إعادة التوليد.') from None


def sound_bed(path, duration):
    """Original corporate instrumental: warm evolving chords, soft pulse and no licensed samples."""
    rng = random.Random(71)
    rate = 22050
    chords = ((130.81, 164.81, 196.00), (110.00, 130.81, 164.81),
              (87.31, 130.81, 174.61), (98.00, 146.83, 196.00))
    beat = .625
    bar = 4*beat
    with wave.open(str(path), 'wb') as output:
        output.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        block = bytearray()
        for n in range(math.ceil(duration * rate)):
            t = n/rate
            edge = max(0, min(1, t/1.4, (duration-t)/1.8))
            phase = t % bar
            idx = int(t/bar) % len(chords)
            mix = min(1, phase/.22)
            def pad(chord):
                return sum(math.sin(2*math.pi*f*t) + .15*math.sin(4*math.pi*f*t) for f in chord)/3
            harmony = (1-mix)*pad(chords[(idx-1)%len(chords)]) + mix*pad(chords[idx])
            b = t % beat
            pulse = math.exp(-b*11)*math.sin(2*math.pi*65*b)
            shimmer = math.exp(-((t % (beat/2))/.045)**2)*rng.uniform(-1,1)
            note = chords[idx][int(t/beat)%3]*2
            pluck = math.exp(-b*5)*min(1,b/.02)*math.sin(2*math.pi*note*t)
            value = edge*(.045*harmony + .018*pulse + .008*shimmer + .012*pluck)
            block.extend(struct.pack('<h', int(value*32767)))
            if len(block) >= 65536:
                output.writeframes(block)
                block.clear()
        output.writeframes(block)


def render(plan, outputs, *, logo=None, fetch=download):
    prerequisites()
    result = {}
    base = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', '-filter_complex_threads', '1']
    with tempfile.TemporaryDirectory(prefix='afaaq-ad-') as folder:
        root = Path(folder)
        durations = []
        speech_durations = []
        for i in range(5):
            audio = root/f'voice-{i}.mp3'
            fetch(outputs[f'voice-{i}'], 'voice', audio)
            try:
                seconds = float(probe(audio)['format']['duration'])
            except (KeyError, ValueError, TypeError):
                raise MediaError('تعذر قراءة مدة التعليق الصوتي.') from None
            if not .3 <= seconds <= 8.0:
                raise MediaError('مدة تعليق اللقطة ' + str(i+1) + ' لا تناسب الإعلان؛ يلزم مراجعة النص قبل إنتاج جديد.')
            speech_durations.append(seconds)
            durations.append(max(5.0, seconds+.25))
        if sum(durations) > 30.5:
            raise MediaError('مدة التعليق تتجاوز 30 ثانية؛ حُفظ الصوت للمراجعة.')
        bed = root/'bed.wav'
        sound_bed(bed, sum(durations))
        for ratio in plan['ratios']:
            w, h = SIZES[ratio]
            segments = []
            for i, scene in enumerate(plan['scenes']):
                duration = durations[i]
                overlay = root/f'card-{i}.png'
                overlay.write_bytes(card(ratio, scene, end=i == 4, logo=logo))
                out = root/f'segment-{i}.mp4'
                inputs = []
                if i < 4:
                    clip = root/f'clip-{i}.mp4'
                    fetch(outputs[f'video-{ratio}-{i}'], 'video', clip)
                    meta = probe(clip)
                    vids = [s for s in meta.get('streams', []) if s.get('codec_type') == 'video']
                    if not vids or not 4.7 <= float(meta['format']['duration']) <= 6.5:
                        raise MediaError('مدة المشهد أو ملف الفيديو لا يطابق خطة الإعلان.')
                    aspect = vids[0]['width']/vids[0]['height']
                    if abs(aspect - w/h) > .08:
                        raise MediaError('مقاس المشهد لا يطابق المقاس المعتمد؛ لم يُقصّ المشهد تلقائيًا.')
                    inputs = ['-protocol_whitelist', 'file,pipe', '-i', str(clip), '-loop', '1', '-i', str(overlay)]
                    # Preserve the full narration and smoothly extend native motion,
                    # instead of rejecting normal 7-second speech or cutting words.
                    stretch = max(1.0, duration / float(meta['format']['duration']))
                    vf = f'[0:v]setpts={stretch}*(PTS-STARTPTS),scale={w}:{h},setsar=1,fps=25,tpad=stop_mode=clone:stop_duration=0.25[bg];[bg][1:v]overlay=0:0[v0]'
                    ai = 2
                else:
                    inputs = ['-loop', '1', '-i', str(overlay)]
                    vf = f'[0:v]scale={w}:{h},setsar=1,fps=25[v0]'
                    ai = 1
                inputs += ['-protocol_whitelist', 'file,pipe', '-i', str(root/f'voice-{i}.mp3')]
                last = 'v0'
                for k, (phrase, start, end) in enumerate(narration_captions(scene.get('voice'), speech_durations[i])):
                    sub = root/f'sub-{i}-{k}.png'
                    sub.write_bytes(subtitle_image(ratio, phrase))
                    inputs += ['-loop', '1', '-i', str(sub)]
                    nxt = f'v{k+1}'
                    # End card subtitle sits above the brand and CTA; other scenes above the headline.
                    y = int(h*(.12 if i == 4 else .60))
                    vf += f";[{last}][{ai+1+k}:v]overlay=(W-w)/2:{y}:enable='gte(t,{start:.3f})*lt(t,{end:.3f})'[{nxt}]"
                    last = nxt
                vf += f';[{last}]null[v]'
                af = f';[{ai}:a]loudnorm=I=-16:TP=-1.5:LRA=11,apad,atrim=duration={duration},aresample=44100[a]'
                command(base + inputs + ['-filter_complex', vf+af, '-map', '[v]', '-map', '[a]',
                    '-t', str(duration), '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '22',
                    '-maxrate', '2500k', '-bufsize', '5000k', '-pix_fmt', 'yuv420p', '-threads', '2',
                    '-c:a', 'aac', '-b:a', '128k', '-ar', '44100', '-ac', '2', str(out)])
                segments.append(out)
            listing = root/'segments.txt'
            listing.write_text(''.join("file '" + p.name + "'\n" for p in segments))
            final = root/'final.mp4'
            command(base + ['-protocol_whitelist', 'file,pipe', '-f', 'concat', '-safe', '1', '-i', str(listing),
                '-i', str(bed), '-filter_complex', '[0:a]asplit=2[voice][key];[1:a]aresample=44100,volume=0.8[bed];[bed][key]sidechaincompress=threshold=0.025:ratio=4:attack=25:release=280[duck];[voice][duck]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]',
                '-map', '0:v:0', '-map', '[a]', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '128k',
                '-movflags', '+faststart', '-t', str(sum(durations)), str(final)])
            meta = probe(final)
            videos = [s for s in meta['streams'] if s['codec_type'] == 'video']
            audios = [s for s in meta['streams'] if s['codec_type'] == 'audio']
            if (len(videos) != 1 or not audios or videos[0]['codec_name'] != 'h264'
                    or (videos[0]['width'], videos[0]['height']) != (w, h)
                    or not 24.8 <= float(meta['format']['duration']) <= 31 or final.stat().st_size > MAX_EXPORT):
                raise MediaError('لم يجتز الملف النهائي فحص المقاس والمدة والصوت والحجم.')
            result[ratio] = {'data': final.read_bytes(), 'duration': float(meta['format']['duration']),
                             'width': w, 'height': h}
    return result
