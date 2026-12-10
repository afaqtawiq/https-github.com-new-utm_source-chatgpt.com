import os

# The live understanding step is an extra model call; unit tests that mock the model transport opt in explicitly.
os.environ.setdefault('WHATSAPP_UNDERSTAND', '0')

os.environ.setdefault('STAFF_CONSULT', '0')
os.environ.setdefault('MGMT_GROUP_ENABLED', '0')
os.environ.setdefault('QUOTE_CHASE', '0')
os.environ.setdefault('WA_BURST_GUARD', '0')
