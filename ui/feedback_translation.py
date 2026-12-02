"""The legacy webpage's translation fallbacks, without its form-upload imports.

Only an explicit Translate request calls these services. Uses the existing httpx
dependency. No Client, Router, credentials, scoring or dataset operations.
"""
import re

import httpx


def to_english(text):
    text = text.strip()
    if not re.search(r'[\u4e00-\u9fff]', text):
        return text
    # Keep the old order: MyMemory, Google, Bing. Do not log user text or URLs.
    with httpx.Client(timeout=6, follow_redirects=True) as client:
        try:
            reply = client.get('https://api.mymemory.translated.net/get',
                               params={'q': text, 'langpair': 'zh-CN|en'})
            reply.raise_for_status()
            data = reply.json()
            result = (data.get('responseData') or {}).get('translatedText') or ''
            if str(data.get('responseStatus')) == '200' and result.strip() and 'MYMEMORY WARNING' not in result:
                return result.strip()
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            pass
        try:
            reply = client.get('https://translate.googleapis.com/translate_a/single',
                               params={'client': 'gtx', 'sl': 'auto', 'tl': 'en', 'dt': 't', 'q': text})
            reply.raise_for_status()
            result = ''.join(segment[0] for segment in reply.json()[0] if segment and segment[0])
            if result.strip():
                return result.strip()
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, IndexError, KeyError):
            pass
        try:
            client.headers.update({'User-Agent': 'Mozilla/5.0', 'Referer': 'https://cn.bing.com/translator'})
            page = client.get('https://cn.bing.com/translator', timeout=8)
            page.raise_for_status()
            match = re.search(r'data-ig="([^"]+)"|"ig"\s*:\s*"([^"]+)"', page.text)
            ig = next((part for part in match.groups() if part), '') if match else ''
            reply = client.post('https://cn.bing.com/ttranslatev3', timeout=8,
                                params={'isVertical': '1', 'IG': ig, 'IID': 'translator.5028',
                                        'from': 'zh-Hans', 'to': 'en'}, json=[{'text': text}])
            reply.raise_for_status()
            data = reply.json()
            result = data[0]['translations'][0]['text']
            if isinstance(result, str) and result.strip():
                return result.strip()
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, IndexError, KeyError):
            pass
    return None
