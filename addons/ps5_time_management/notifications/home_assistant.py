"""Use the add-on's scoped Core proxy token, never a stored user credential."""
import json
import os
import re
from urllib.request import Request, urlopen

TARGET_PATTERN = re.compile(r'^notify\.mobile_app_[a-z0-9_]+$')


class NotificationError(RuntimeError):
    pass


def core_request(path, data=None):
    token = os.environ.get('SUPERVISOR_TOKEN')
    if not token:
        raise NotificationError('Home Assistant notification access is unavailable')
    request = Request('http://supervisor/core/api' + path,
                      data=None if data is None else json.dumps(data).encode(),
                      headers={'Authorization': 'Bearer ' + token,
                               'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=5) as response:
            return json.load(response)
    except Exception:
        # Neither tokens nor raw upstream responses belong in logs or the UI.
        raise NotificationError('Home Assistant could not complete the notification request') from None


def list_targets():
    services = core_request('/services')
    notify = next((d.get('services', {}) for d in services if d.get('domain') == 'notify'), {})
    targets = []
    for name in sorted(notify):
        target = 'notify.' + name
        if TARGET_PATTERN.fullmatch(target):
            label = name.removeprefix('mobile_app_').replace('_', ' ')
            targets.append({'id': target, 'name': label})
    return targets


def send_notification(target, title, message, tag):
    if not isinstance(target, str) or not TARGET_PATTERN.fullmatch(target):
        raise NotificationError('Select a Home Assistant mobile notification device')
    return core_request('/services/notify/' + target.split('.', 1)[1], {
        'title': title, 'message': message,
        'data': {'tag': tag, 'group': 'ps5-time-management'}})
