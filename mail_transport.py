"""FELTUS transactional mail transport.

Uses Resend when RESEND_API_KEY and RESEND_FROM are configured; otherwise an
explicitly configured TLS SMTP account. Credentials are read only at runtime
from process environment variables. Never place keys in frontend code or ZIPs.
"""
import base64
import json
import os
import smtplib
import ssl
import urllib.error
import urllib.request
from email.message import EmailMessage

API_URL = 'https://api.resend.com/emails'


def provider():
    if os.getenv('RESEND_API_KEY') and os.getenv('RESEND_FROM'):
        return 'resend'
    if all(os.getenv(k) for k in ('SMTP_HOST', 'SMTP_USER', 'SMTP_PASSWORD')):
        return 'smtp'
    return None


def configured():
    return provider() is not None


def send_email(recipient, subject, text, pdf=None, pdf_filename='FELTUS_Executed_Services_Agreement.pdf'):
    """Send transactional mail to one fixed recipient; report failure safely.

    Never log authorization headers, credentials, verification codes or full
    Resend HTTP error bodies. The configured sender must be verified in Resend.
    """
    selected = provider()
    if not selected:
        raise RuntimeError('Email transport not configured. Configure a verified Resend sender or SMTP.')
    if recipient not in ('kymfeltus@gmail.com', 'mrgencpsychiatry@gmail.com'):
        raise ValueError('Unauthorized mail recipient')
    if selected == 'resend':
        payload = {'from': os.environ['RESEND_FROM'],
                   'to': [recipient], 'subject': subject, 'text': text}
        if pdf is not None:
            payload['attachments'] = [{'filename': pdf_filename,
                                       'content': base64.b64encode(pdf).decode('ascii')}]
        data = json.dumps(payload).encode('utf-8')
        req = urllib.request.Request(API_URL, data=data, method='POST', headers={
            'Authorization': 'Bearer ' + os.environ['RESEND_API_KEY'],
            'Content-Type': 'application/json',
            'User-Agent': 'FELTUS-Implementation-Workspace/8.0'})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                result = json.loads(resp.read(8192).decode('utf-8'))
                if not (200 <= resp.status < 300 and result.get('id')):
                    raise RuntimeError('Resend did not confirm acceptance of the message.')
                return result['id']
        except urllib.error.HTTPError as exc:
            # Do not expose upstream payload; it can include personally sensitive details.
            raise RuntimeError('Resend refused the message (HTTP ' + str(exc.code) + '). Check sender domain verification and API key permissions.') from None
        except urllib.error.URLError:
            raise RuntimeError('Resend could not be reached. Check network connectivity.') from None
    message = EmailMessage()
    message['From'] = os.getenv('SMTP_FROM', os.environ['SMTP_USER'])
    message['To'] = recipient
    message['Subject'] = subject
    message.set_content(text)
    if pdf is not None:
        message.add_attachment(pdf, maintype='application', subtype='pdf', filename=pdf_filename)
    with smtplib.SMTP(os.environ['SMTP_HOST'], int(os.getenv('SMTP_PORT', '587')), timeout=30) as client:
        client.starttls(context=ssl.create_default_context())
        client.login(os.environ['SMTP_USER'], os.environ['SMTP_PASSWORD'])
        client.send_message(message)
    return 'smtp-accepted'
