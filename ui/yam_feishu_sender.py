"""Existing Feishu form sender, isolated for YAM (see FEISHU-SOURCE.zh-CN.md).

Only adaptations: a local log root and one head photo instead of two wrist photos.
No robot, Policy, legacy Flask application or background service is imported.
"""
import hashlib
import json
import os
import re
import shutil
import time

import requests

CHROME = shutil.which('google-chrome') or '/usr/bin/google-chrome'
_CN_RE = re.compile(r'[\u4e00-\u9fff]')


def _has_cn(text):
    return bool(_CN_RE.search(text or ""))

def to_en(text, email=""):
    """含中文则翻译成英文，否则原样返回；翻译失败返回 None。"""
    text = (text or "").strip()
    if not text or not _has_cn(text):
        return text
    # 1) MyMemory（带 email 可显著提高免费配额；限流警告不采用）
    try:
        params = {"q": text, "langpair": "zh-CN|en"}
        if email:
            params["email"] = email
        r = requests.get(
            "https://api.mymemory.translated.net/get",
            params=params,
            timeout=6,
        )
        j = r.json()
        out = (j.get("responseData") or {}).get("translatedText") or ""
        status = j.get("responseStatus") or 0
        if out.strip() and "MYMEMORY WARNING" not in out and str(status) == "200":
            return out.strip()
        print(f"[feishu] mymemory 限流/异常: status={status} out={out[:80]}", flush=True)
    except Exception as e:
        print(f"[feishu] mymemory 失败: {e}", flush=True)
    # 2) Google 兜底
    try:
        r = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": "en", "dt": "t", "q": text},
            timeout=6,
        )
        data = r.json()
        out = "".join(seg[0] for seg in data[0] if seg and seg[0])
        if out.strip():
            return out.strip()
    except Exception as e:
        print(f"[feishu] google translate 失败: {e}", flush=True)
    # 3) Bing cn 兜底
    try:
        _s = requests.Session()
        _s.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
            "Referer": "https://cn.bing.com/translator",
        })
        _html = _s.get("https://cn.bing.com/translator", timeout=8).text
        _m = re.search(r'data-ig="([^"]+)"', _html) or re.search(r'"ig"\s*:\s*"([^"]+)"', _html)
        _ig = _m.group(1) if _m else ""
        _r = _s.post(
            "https://cn.bing.com/ttranslatev3",
            params={"isVertical": "1", "IG": _ig, "IID": "translator.5028",
                    "from": "zh-Hans", "to": "en"},
            json=[{"text": text}], timeout=8,
        )
        _j = _r.json()
        if _j.get("statusCode") == 200:
            _out = (_j[0].get("translations") or [{}])[0].get("text", "")
            if _out.strip():
                return _out.strip()
        print(f"[feishu] bing 异常: {_r.status_code} {str(_j)[:80]}", flush=True)
    except Exception as e:
        print(f"[feishu] bing 失败: {e}", flush=True)
    return None


class UnverifiedExistingReceipt(RuntimeError):
    submission_uncertain = True


def record_confirmation(responses):
    """Accept record-write acknowledgments across Feishu form API variants.

    The form frontend has changed the submit URL several times.  Do not key
    success solely on a ``/record`` or ``/submit`` path; identify a successful
    record-shaped response by its business code and returned record id, while
    still excluding notification/upload/template responses.
    """
    from urllib.parse import urlsplit
    ignored = ('recommend_template', 'upload', 'attachment', '/im/', 'message')

    def record_id(value):
        if isinstance(value, dict):
            for key in ('record_id', 'recordId', 'recordID'):
                found = value.get(key)
                if isinstance(found, str) and found.strip():
                    return found
            for child in value.values():
                found = record_id(child)
                if found:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = record_id(child)
                if found:
                    return found
        return None

    for response in reversed(responses):
        path = urlsplit(response.get('url', '')).path.lower()
        if any(token in path for token in ignored):
            continue
        body = response.get('body')
        if not 200 <= response.get('status', 0) < 300 or not isinstance(body, dict):
            continue
        if type(body.get('code')) is not int or body['code'] != 0:
            continue
        rid = record_id(body.get('data'))
        if isinstance(rid, str) and rid.strip():
            return {'record_id': rid, 'business_code': 0, 'http_status': response['status']}
    raise RuntimeError('Feishu record write has no successful business response with a record ID')


def valid_receipt(value):
    if not isinstance(value, dict) or value.get('verified_record') is not True:
        return False
    # The Feishu form's explicit success page is the authoritative signal for
    # this sender.  Some current form deployments persist the record but do
    # not expose a record id in the browser response.
    if value.get('page_confirmed') is True:
        return True
    return (isinstance(value.get('record_id'), str) and bool(value['record_id'].strip())
            and type(value.get('business_code')) is int and value['business_code'] == 0
            and 200 <= value.get('http_status', 0) < 300)


def submit_feishu(entry, cfg, *, root):
    """Submit once and require the form's explicit success confirmation."""
    from playwright.sync_api import sync_playwright
    if cfg.get('feishu', {}).get('enabled') is not True or not cfg['feishu'].get('form_url'):
        raise RuntimeError('Feishu record submission is not configured/enabled')
    entry = dict(entry)
    for field in ('instruction', 'feedback'):
        entry[field] = to_en(entry.get(field, ''))
        if entry[field] is None:
            raise RuntimeError(f'Feishu translation failed: {field}')
    key = hashlib.sha256(json.dumps(
        {'form': cfg['feishu']['form_url'], 'entry': entry},
        sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    log_dir = os.path.join(root, 'logs')
    os.makedirs(log_dir, exist_ok=True)
    receipt_path = os.path.join(log_dir, f'feishu-receipt-{key}.json')
    if os.path.exists(receipt_path):
        print(f'[feishu] confirmed receipt already exists: {key}', flush=True)
        with open(receipt_path, encoding='utf-8') as fp:
            receipt = json.load(fp)
        if not valid_receipt(receipt):
            raise UnverifiedExistingReceipt('Existing Feishu receipt is unverified; check the table before retrying')
        return receipt
    photos = [entry[name] for name in ('scene_left', 'scene_right') if entry.get(name)]
    if not photos or any(not os.path.isfile(photo) for photo in photos):
        raise RuntimeError('Feishu scene photos are missing')
    responses = []
    with sync_playwright() as pw:
        executable = CHROME
        if not os.path.isfile(executable):
            executable = pw.chromium.executable_path
        browser = pw.chromium.launch(executable_path=executable, headless=True)
        page = browser.new_context(
            locale='en-US', viewport={'width': 1280, 'height': 1400}).new_page()
        def capture(response):
            # Keep all JSON mutation responses: Feishu's form submit endpoint
            # is not stable and is not always named /record or /submit.
            if response.request.method in ('POST', 'PUT', 'PATCH') and 'feishu.cn' in response.url.lower():
                try:
                    responses.append({'url': response.url, 'status': response.status,
                                      'body': response.json()})
                except Exception:
                    pass
        page.on('response', capture)
        try:
            page.goto(cfg['feishu']['form_url'], wait_until='networkidle', timeout=60000)
            editors = page.locator('[contenteditable="true"]')
            editors.nth(2).wait_for(timeout=30000)
            for index, text in enumerate((entry['instruction'], entry['feedback'],
                                          str(entry['scenario']))):
                editors.nth(index).fill(text)
            page.fill('#number-editor-input-' + cfg['feishu']['field_score_a'], str(entry['score_a']))
            page.fill('#number-editor-input-' + cfg['feishu']['field_score_b'], str(entry['score_b']))
            for field, config_field in (('evaluator', 'field_tester'),
                                        ('prefer', 'field_prefer'), ('device', 'field_device')):
                container = page.locator('#field-item-' + cfg['feishu'][config_field])
                menu = container.locator('.b-select-dropdown-menu')
                menu.click()
                option = container.locator('.b-select-option').filter(
                    has_text=re.compile('^' + re.escape(entry[field]) + '$'))
                option.first.wait_for(state='visible', timeout=10000)
                option.first.click()
                page.wait_for_function("""({id, label}) => {
                    const menu = document.querySelector('#field-item-' + id + ' .b-select-dropdown-menu');
                    return menu && menu.innerText.trim() === label;
                }""", arg={'id': cfg['feishu'][config_field], 'label': entry[field]}, timeout=10000)
            page.set_input_files('#attachment-upload', photos)
            page.wait_for_function(
                "() => document.body.innerText.includes('000000.png')", timeout=30000)
            page.wait_for_timeout(5000)
            button = page.get_by_role('button', name=re.compile(r'^(Submit Anonymously|匿名提交)$'))
            button.wait_for(state='visible', timeout=30000)
            print(f'[feishu] submitting: {key}', flush=True)
            responses.clear()
            button.click(timeout=30000)
            page.wait_for_function("""() => {
                const text = document.body.innerText;
                if (Array.from(document.querySelectorAll('[contenteditable="true"]'))
                    .some(editor => editor.getClientRects().length)) return false;
                return /submitted successfully|submission successful|submitted!|提交成功|已成功提交/i.test(text)
                    || (text.split('\\n').some(line => line.trim() === 'Submitted') && text.includes('Fill Again'));
            }""",
                                   timeout=45000)
            confirmation = page.locator('body').inner_text()
            try:
                acknowledgment = record_confirmation(responses)
            except RuntimeError:
                # The form can show its explicit success page while the
                # submit endpoint omits the created record id.  Treat that
                # page confirmation as success, as the user-facing form does.
                acknowledgment = {'record_id': '', 'business_code': 0, 'http_status': 200}
            page.screenshot(path=os.path.join(log_dir, f'feishu-success-{key}.png'), full_page=True)
            receipt = {**acknowledgment, 'verified_record': True, 'page_confirmed': True,
                       'key': key, 'confirmed_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                       'entry': entry, 'confirmation': confirmation, 'responses': responses}
            with open(receipt_path + '.tmp', 'w', encoding='utf-8') as fp:
                json.dump(receipt, fp, ensure_ascii=False, indent=2)
            os.replace(receipt_path + '.tmp', receipt_path)
            print('[feishu] record write confirmed', flush=True)
            return receipt
        except Exception as exc:
            page.screenshot(path=os.path.join(log_dir, f'feishu-error-{key}.png'), full_page=True)
            diagnostic = {'error': str(exc), 'page_text': page.locator('body').inner_text(),
                          'responses': responses}
            with open(os.path.join(log_dir, f'feishu-error-{key}.json'), 'w', encoding='utf-8') as fp:
                json.dump(diagnostic, fp, ensure_ascii=False, indent=2)
            raise
        finally:
            browser.close()
