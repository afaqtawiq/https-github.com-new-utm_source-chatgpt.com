import os

# The live understanding step is an extra model call; unit tests that mock the model transport opt in explicitly.
os.environ.setdefault('WHATSAPP_UNDERSTAND', '0')
