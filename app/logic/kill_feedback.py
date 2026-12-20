"""Local-player kill feedback from GSI counters, with no memory/port access.

Rewards are style presentation scores estimated from the active weapon, as in
KillConfirm's rule fallback. They are not claimed to be the player's wallet.
An active weapon is context, not proof of which weapon killed a victim.
"""
from pathlib import Path


def _count(value):
    return value if type(value) is int and 0 <= value <= 10_000_000 else None


def _mapping(value):
    return value if isinstance(value, dict) else {}


WEAPONS = {'ak47': 'AK-47', 'm4a1': 'M4A4', 'm4a1_silencer': 'M4A1-S',
           'glock': 'Glock-18', 'hkp2000': 'P2000', 'usp_silencer': 'USP-S',
           'deagle': 'Desert Eagle', 'elite': 'Dual Berettas', 'fiveseven': 'Five-SeveN',
           'galilar': 'Galil AR', 'sg556': 'SG 553', 'ssg08': 'SSG 08',
           'scar20': 'SCAR-20', 'mp5sd': 'MP5-SD', 'ump45': 'UMP-45',
           'bizon': 'PP-Bizon', 'sawedoff': 'Sawed-Off', 'mag7': 'MAG-7',
           'mac10': 'MAC-10', 'cz75a': 'CZ75-Auto', 'tec9': 'Tec-9', 'taser': 'Zeus x27'}


def weapon_context(player, mode=''):
    weapons = _mapping(player.get('weapons'))
    active = next((_mapping(item) for item in weapons.values()
                   if _mapping(item).get('state') == 'active'), {})
    name = active.get('name', '')
    name = name.removeprefix('weapon_')[:40] if isinstance(name, str) else ''
    kind = active.get('type', '')
    label = WEAPONS.get(name, name.upper())
    reward = 300
    if kind == 'Knife' or name.startswith('knife'):
        label, reward = 'Knife', 1500
    elif kind == 'Shotgun': reward = 900
    elif kind == 'Submachine Gun' and name != 'p90': reward = 600
    elif name in ('awp', 'cz75a'): reward = 100
    if mode == 'casual': reward //= 2
    return label, reward


def ammo_decreases(current, previous_weapons):
    """Yield matching GSI inventory slots whose clip count decreased."""
    previous_weapons = _mapping(previous_weapons)
    for slot, item in _mapping(current).items():
        item, old = _mapping(item), _mapping(previous_weapons.get(slot))
        now_ammo, old_ammo = _count(item.get('ammo_clip')), _count(old.get('ammo_clip'))
        if (item.get('name') == old.get('name') and now_ammo is not None
                and old_ammo is not None and now_ammo < old_ammo):
            yield old, item


def kill_weapon_context(player, previous_weapons, mode=''):
    """Best-effort inventory attribution; a switch alone is not a kill event."""
    current = _mapping(player.get('weapons'))
    previous_weapons = _mapping(previous_weapons)
    fired = [dict(item, state='active') for _, item in ammo_decreases(current, previous_weapons)]
    if len(fired) == 1:
        return weapon_context({'weapons': {'fired': fired[0]}}, mode)
    active = next((_mapping(item) for item in current.values()
                   if _mapping(item).get('state') == 'active'), {})
    old_active = next((_mapping(item) for item in previous_weapons.values()
                       if _mapping(item).get('state') == 'active'), {})
    if (not fired and active.get('name') and active.get('name') == old_active.get('name')
            and active.get('type') not in ('Grenade', 'C4')):
        return weapon_context(player, mode)
    return '', 150 if mode == 'casual' else 300


class KillFeedbackTracker:
    def __init__(self): self.clear()

    def clear(self):
        self.previous = None
        self.score = 0
        self.dead = False
        self.weapons = {}

    def final_kill(self, packet):
        """Compare the last live sample to the result without crossing a player/life boundary."""
        if self.previous is None or self.dead:
            return None
        (name, number, identity, team), kills, hs, deaths, phase = self.previous
        player = _mapping(packet.get('player'))
        state, stats = _mapping(player.get('state')), _mapping(player.get('match_stats'))
        current = _count(stats.get('kills'))
        if (phase != 'live' or _mapping(packet.get('provider')).get('steamid') != identity
                or player.get('steamid') != identity or player.get('team') != team
                or player.get('activity') == 'spectating'
                or player.get('spectarget') not in (None, 0, '0', -1, '-1', '')
                or _count(state.get('health')) == 0 or stats.get('deaths', deaths) != deaths
                or current is None or not 0 < current - kills <= 50):
            return None
        # CS2 can advance map.round in the same packet as the deciding kill.
        game_map = _mapping(packet.get('map'))
        if game_map.get('name') != name or game_map.get('round', number) not in (
                number, number + 1 if type(number) is int else number):
            return None
        current_hs = _count(state.get('round_killhs'))
        return dict(kill_delta=current - kills, headshot=(
            hs is not None and current_hs is not None and current_hs - hs == current - kills))

    def observe(self, packet):
        packet = _mapping(packet)
        player, provider = _mapping(packet.get('player')), _mapping(packet.get('provider'))
        game_map, round_info = _mapping(packet.get('map')), _mapping(packet.get('round'))
        state, stats = _mapping(player.get('state')), _mapping(player.get('match_stats'))
        local, identity = provider.get('steamid'), player.get('steamid')
        if (not game_map.get('name') or not identity or player.get('team') not in ('T', 'CT')
                or (local and local != identity) or player.get('activity') == 'spectating'
                or player.get('spectarget') not in (None, 0, '0', -1, '-1', '')):
            self.clear(); return None
        kills, headshots = _count(stats.get('kills')), _count(state.get('round_killhs'))
        if kills is None:
            self.previous = None; return None
        deaths = _count(stats.get('deaths'))
        key = (game_map.get('name'), game_map.get('round'), identity, player.get('team'))
        current = (key, kills, headshots, deaths, round_info.get('phase'))
        previous, self.previous = self.previous, current
        old_weapons = self.weapons
        self.weapons = {slot: dict(_mapping(item))
                        for slot, item in _mapping(player.get('weapons')).items()}
        health = state.get('health')
        respawn = health is not None and health > 0 and self.dead
        self.dead = health == 0
        reset = (previous is None or previous[0] != key or kills < previous[1] or respawn
                 or (deaths is not None and previous[3] is not None and deaths != previous[3])
                 or (current[4] == 'freezetime' and previous[4] != 'freezetime'))
        if reset:
            self.score = 0; return None
        delta = kills - previous[1]
        if not delta: return None
        # A mixed coalesced packet provides no per-victim order. Do not turn
        # every kill into a headshot or attach a late counter to the next kill.
        headshot = None
        if headshots is not None and previous[2] is not None:
            difference = headshots - previous[2]
            if difference == delta: headshot = True
            elif difference == 0: headshot = False
        weapon, reward = kill_weapon_context(player, old_weapons, game_map.get('mode'))
        self.score = min(10_000_000, self.score + min(delta, 50)*reward)
        return {'headshot': headshot, 'kill_delta': min(delta, 50), 'weapon': weapon,
                'target': '恐怖分子' if player.get('team') == 'CT' else '反恐精英',
                'reward': reward*min(delta, 50), 'score': self.score,
                'reward_estimated': True}


def select_kill_icon(visual, count, headshot=False):
    """Resolve existing media, including headshot-only advanced slots."""
    slots = visual.get('kill_icons_1_5', [])
    slots = slots if isinstance(slots, list) else []
    slot = {}
    if visual.get('kill_icon_is_advanced'):
        configured = [i for i, item in enumerate(slots) if isinstance(item, dict)
                      and (item.get('path') or item.get('headshot_path'))]
        index = min(max(0, count-1), max(configured, default=0))
        slot = _mapping(slots[index]) if index < len(slots) else {}
    candidates = []
    disabled=slot.get('headshot_disabled',False) if visual.get('kill_icon_is_advanced') else visual.get('kill_icon_headshot_disabled',False)
    if headshot is True and not disabled:
        series = visual.get('kill_icon_headshot_series', [])
        if not visual.get('kill_icon_is_advanced') and isinstance(series, list) and series:
            candidates.append(series[min(max(0, count-1), len(series)-1)])
        candidates.extend((slot.get('headshot_path'), visual.get('kill_icon_headshot_path')))
    candidates.append(slot.get('path'))
    series = visual.get('kill_icon_series', [])
    if not visual.get('kill_icon_is_advanced') and isinstance(series, list) and series:
        candidates.append(series[min(max(0, count-1), len(series)-1)])
    candidates.append(visual.get('kill_icon_path'))
    return next((path for path in candidates if isinstance(path, str) and path and Path(path).is_file()), '')


def _percent(value, default):
    try:
        return max(0, min(100, int(value)))
    except (ValueError, TypeError, OverflowError):
        return default


def kill_master_volume(event):
    # Legacy streaks ignored the disabled basic slider. Keep their original gain.
    return _percent(event.get('master_volume'), 100) if event.get('is_advanced') else 100


def kill_sound_volume(event, level):
    return _percent(level, 50) * kill_master_volume(event) / 100


def configured_headshot_sound(events, count):
    """Resolve an explicit, enabled headshot override; missing media falls back."""
    if not isinstance(events,list):return None
    for event in events:
        if not isinstance(event,dict) or event.get('event')!='headshot' or event.get('enabled') is False:continue
        path,level=event.get('sound'),event.get('volume',50)
        slots=event.get('sounds_1_5',[])
        if event.get('is_advanced') and isinstance(slots,list):
            configured=[i for i,item in enumerate(slots[:50]) if isinstance(item,dict) and item.get('path')]
            if configured:
                item=_mapping(slots[min(max(0,count-1),max(configured))])
                candidate=item.get('path')
                if isinstance(candidate,str) and Path(candidate).is_file():path,level=candidate,item.get('volume',50)
        if isinstance(path,str) and path and Path(path).is_file():return path,kill_sound_volume(event, level)
    return None
