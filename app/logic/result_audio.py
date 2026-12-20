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
        self.cancel_shot()
        self.key = None
        self.kills = self.deaths = self.health = None
        self.death_played = False

    def cancel_shot(self):
        self.timer.stop()
        self.weapons = {}
        self.pending_until = None

    def confirm_death(self, packet):
        """Consume only explicit local death evidence, never the observed player's stats."""
        if not self.key or self.death_played:
            return False
        player = _mapping(packet.get('player'))
        provider = _mapping(packet.get('provider')).get('steamid')
        if (not provider or provider != self.key[2] or player.get('steamid') != provider
                or _mapping(packet.get('map')).get('name') != self.key[0]
                or player.get('team', self.key[3]) != self.key[3]):
            return False
        health = _count(_mapping(player.get('state')).get('health'))
        deaths = _count(_mapping(player.get('match_stats')).get('deaths'))
        if not self._died(health, deaths):
            return False
        self.death_played = True
        self.cancel_shot()
        self.play('player_death')
        return True

    def _died(self, health, deaths):
        return ((deaths is not None and self.deaths is not None and deaths > self.deaths)
                or (health == 0 and self.health is not None and self.health > 0))

    def _no_kill(self):
        if self.pending_until is not None:
            self.pending_until = None
            self.play('awp_result', miss=True)

    def observe(self, packet, *, awp):
        """Return True when the dedicated AWP kill track was requested."""
        player = _mapping(packet.get('player'))
        game_map = _mapping(packet.get('map'))
        identity = player.get('steamid')
        provider = _mapping(packet.get('provider')).get('steamid')
        phase = _mapping(packet.get('round')).get('phase')
        if (not game_map.get('name') or not identity or (provider and provider != identity)
                or game_map.get('phase') == 'gameover' or phase == 'freezetime'):
            self.reset()
            return False
        if (player.get('activity') == 'spectating' or player.get('team') not in ('CT', 'T')
                or player.get('spectarget') not in (None, 0, '0', -1, '-1', '')):
            self.cancel_shot()
            if self.key and game_map.get('round') == self.key[1]:
                self.confirm_death(packet)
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

        last_health, last_kills = self.health, self.kills
        died = self._died(health, deaths)
        if health is not None:
            self.health = health
        if deaths is not None:
            self.deaths = deaths
        if kills is not None:
            self.kills = kills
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
