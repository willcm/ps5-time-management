"""Use the add-on's scoped Core proxy token, never a stored user credential."""
import json
import os
import re
from urllib.request import Request, urlopen
from urllib.parse import urlencode

TARGET_PATTERN = re.compile(r'^notify\.mobile_app_[a-z0-9_]+$')


class NotificationError(RuntimeError):
    pass


def core_request(path, data=None, timeout=5):
    token = os.environ.get('SUPERVISOR_TOKEN')
    if not token:
        raise NotificationError('Home Assistant notification access is unavailable')
    request = Request('http://supervisor/core/api' + path,
                      data=None if data is None else json.dumps(data).encode(),
                      headers={'Authorization': 'Bearer ' + token,
                               'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=timeout) as response:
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


# Home Assistant MediaPlayerEntityFeature flags. Require an announcement overlay
# rather than assuming that every player capable of music can interrupt safely.
PLAY_MEDIA = 512
MEDIA_ANNOUNCE = 1048576
PLAYER_PATTERN = re.compile(r'^media_player\.[a-z0-9_]+$')
TTS_PATTERN = re.compile(r'^tts\.[a-z0-9_]+$')


def announcement_devices():
    targets, engines = [], []
    for state in core_request('/states'):
        entity_id = state.get('entity_id', '')
        attrs = state.get('attributes', {})
        item = {'id': entity_id, 'name': attrs.get('friendly_name') or entity_id,
                'available': state.get('state') != 'unavailable'}
        if TTS_PATTERN.fullmatch(entity_id):
            # TTS entities report "unknown" until first use; that is normal.
            engines.append(item)
        elif PLAYER_PATTERN.fullmatch(entity_id):
            features = attrs.get('supported_features', 0)
            if (type(features) is int and features & PLAY_MEDIA
                    and features & MEDIA_ANNOUNCE):
                item['available'] = state.get('state') not in ('unavailable', 'unknown', 'off')
                targets.append(item)
    return {'targets': sorted(targets, key=lambda d: d['name'].casefold()),
            'engines': sorted(engines, key=lambda d: d['name'].casefold())}


def send_announcement(target, engine, message, volume=None):
    if not isinstance(target, str) or not PLAYER_PATTERN.fullmatch(target):
        raise NotificationError('Select an announcement device')
    if not isinstance(engine, str) or not TTS_PATTERN.fullmatch(engine):
        raise NotificationError('Select a speech voice service')
    if volume is not None and (type(volume) is not int or not 1 <= volume <= 100):
        raise NotificationError('Announcement volume must be between 1 and 100')
    devices = announcement_devices()
    if not any(d['id'] == target and d['available'] for d in devices['targets']):
        raise NotificationError('The selected announcement device is unavailable or no longer supports announcements')
    if not any(d['id'] == engine and d['available'] for d in devices['engines']):
        raise NotificationError('The selected speech voice service is unavailable')
    # No device names, entity IDs, provider, or household-specific routing here.
    # Integrations supporting extra.volume (including Sonos) apply it to this
    # announcement only. Never alter the normal player volume as a fallback.
    payload = {
        'entity_id': target, 'announce': True, 'media_content_type': 'music',
        'media_content_id': 'media-source://tts/' + engine + '?' + urlencode({
            'message': message, 'cache': 'true'})}
    if volume is not None:
        payload['extra'] = {'volume': volume}
    return core_request('/services/media_player/play_media', payload, timeout=30)
