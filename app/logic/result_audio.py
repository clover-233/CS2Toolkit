"""Correlate local GSI snapshots for optional realtime sound events."""
import time

from PySide6.QtCore import QTimer, Qt

from .kill_feedback import _count, _mapping, ammo_decreases


class ResultAudioTracker:
    WAIT_MS = 450

    def __init__(self, parent, play):
        self.play = play
        self.timer = QTimer(parent)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self._no_kill)
        self.reset()

    def reset(self):
        self.timer.stop()
        self.key = None
        self.weapons = {}
        self.kills = self.deaths = self.health = None
        self.pending_until = None
        self.death_played = False

    def _no_kill(self):
        if self.pending_until is not None:
            self.pending_until = None
            self.play('awp_result', miss=True)

    def observe(self, packet, *, awp):
        """Return True only if a custom AWP sound owns this kill."""
        player = _mapping(packet.get('player'))
        game_map = _mapping(packet.get('map'))
        identity = player.get('steamid')
        provider = _mapping(packet.get('provider')).get('steamid')
        phase = _mapping(packet.get('round')).get('phase')
        if (not game_map.get('name') or not identity or (provider and provider != identity)
                or player.get('activity') == 'spectating' or player.get('team') not in ('CT', 'T')
                or player.get('spectarget') not in (None, 0, '0', -1, '-1', '')
                or game_map.get('phase') == 'gameover' or phase == 'freezetime'):
            self.reset()
            return False

        stats = _mapping(player.get('match_stats'))
        health = _count(_mapping(player.get('state')).get('health'))
        kills, deaths = _count(stats.get('kills')), _count(stats.get('deaths'))
        # The round counter may advance in the same packet as the final death.
        # Keep the local baseline until that last result has been consumed.
        number = self.key[1] if phase == 'over' and self.key else game_map.get('round')
        key = (game_map['name'], number, identity, player['team'])
        if (key != self.key or (kills is not None and self.kills is not None and kills < self.kills)
                or (deaths is not None and self.deaths is not None and deaths < self.deaths)):
            self.reset()
            self.key = key
            self.death_played = health == 0

        last_health, last_deaths, last_kills = self.health, self.deaths, self.kills
        if health is not None:
            self.health = health
        if deaths is not None:
            self.deaths = deaths
        if kills is not None:
            self.kills = kills
        death_added = deaths is not None and last_deaths is not None and deaths > last_deaths
        died = death_added or (health == 0 and last_health is not None and last_health > 0)
        if died and not self.death_played:
            self.play('player_death')
            self.death_played = True
        if health and not died:
            self.death_played = False

        previous = self.weapons
        self.weapons = _mapping(player.get('weapons')) if awp and self.health else {}
        if not awp or died or not self.health or not last_health:
            self.timer.stop()
            self.pending_until = None
            return False

        now = packet.get('_toolkit_received_at', time.monotonic())
        if self.pending_until is not None and now >= self.pending_until:
            self.timer.stop()
            self._no_kill()
        changes = list(ammo_decreases(self.weapons, previous))
        if changes:
            old, item = changes[0]
            if (len(changes) == 1 and item.get('name') == 'weapon_awp'
                    and old.get('state') != 'reloading' and item.get('state') != 'reloading'
                    and (old.get('state') == 'active' or item.get('state') == 'active')
                    and last_kills is not None):
                self.pending_until = now + self.WAIT_MS / 1000
                self.timer.start(max(1, round((self.pending_until - time.monotonic()) * 1000)))
            elif self.pending_until is not None:
                # Another inventory slot fired. Don't assign its kill to the AWP.
                self.timer.stop()
                self._no_kill()
        if self.pending_until is not None and kills is not None and last_kills is not None and kills > last_kills:
            self.timer.stop()
            self.pending_until = None
            return self.play('awp_result')
        if phase == 'over':
            self.reset()
        return False
