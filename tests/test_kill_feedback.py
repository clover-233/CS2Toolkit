import importlib.util
import tempfile
from pathlib import Path
import unittest


def packet(kills=0, hs=0, **changes):
    value = {'provider': {'steamid': 'local'}, 'map': {'name': 'de_test', 'round': 1},
             'round': {'phase': 'live'}, 'player': {'steamid': 'local', 'team': 'CT',
             'activity': 'playing', 'state': {'health': 100, 'round_killhs': hs},
             'match_stats': {'kills': kills, 'deaths': 0},
             'weapons': {'weapon_0': {'name': 'weapon_ak47', 'state': 'active', 'type': 'Rifle'}}}}
    for key, item in changes.items():
        value[key] = item
    return value


class KillFeedbackTests(unittest.TestCase):
    def module(self):
        self.assertIsNotNone(importlib.util.find_spec('app.logic.kill_feedback'),
                             'GSI headshot classification has not been implemented')
        from app.logic import kill_feedback
        return kill_feedback

    def test_headshots_follow_counter_deltas_and_duplicate_packets_do_not_replay(self):
        tracker = self.module().KillFeedbackTracker()
        self.assertIsNone(tracker.observe(packet(20, 3)))
        event = tracker.observe(packet(21, 4))
        self.assertIs(event['headshot'], True)
        self.assertEqual(event['weapon'], 'AK-47')
        self.assertEqual(event['target'], '恐怖分子')
        self.assertIsNone(tracker.observe(packet(21, 4)))
        self.assertIs(tracker.observe(packet(22, 4))['headshot'], False)

    def test_delayed_headshot_count_is_not_assigned_to_the_next_kill(self):
        tracker = self.module().KillFeedbackTracker()
        tracker.observe(packet())
        tracker.observe(packet(1, 0))
        self.assertIsNone(tracker.observe(packet(1, 1)))
        self.assertIs(tracker.observe(packet(2, 1))['headshot'], False)

    def test_mixed_batch_does_not_claim_every_kill_is_a_headshot(self):
        tracker = self.module().KillFeedbackTracker()
        tracker.observe(packet())
        event = tracker.observe(packet(3, 1))
        self.assertIsNone(event['headshot'])
        self.assertEqual(event['kill_delta'], 3)
        self.assertIs(tracker.observe(packet(5, 3))['headshot'], True)

    def test_missing_fields_spectating_and_new_sessions_only_rebaseline(self):
        tracker = self.module().KillFeedbackTracker()
        tracker.observe(packet())
        missing = packet(1); missing['player']['state'].pop('round_killhs')
        self.assertIsNone(tracker.observe(missing)['headshot'])
        self.assertIsNone(tracker.observe(packet(2, 2))['headshot'])
        observed = packet(50, 40); observed['player']['steamid'] = 'other'
        self.assertIsNone(tracker.observe(observed))
        self.assertIsNone(tracker.observe(packet(2, 2)))
        self.assertIsNone(tracker.observe(packet(0, 0, map={'name': 'de_other', 'round': 0})))
        self.assertIs(tracker.observe(packet(1, 1, map={'name': 'de_other', 'round': 0}))['headshot'], True)

    def test_round_and_respawn_clear_old_headshot_and_display_score_baselines(self):
        tracker = self.module().KillFeedbackTracker()
        tracker.observe(packet())
        self.assertEqual(tracker.observe(packet(1, 1))['score'], 300)
        changed = packet(1, 0); changed['map']['round'] = 2
        self.assertIsNone(tracker.observe(changed))
        following = packet(2, 1); following['map']['round'] = 2
        self.assertEqual(tracker.observe(following)['score'], 300)
        respawn = packet(2, 0); respawn['map']['round'] = 2
        respawn['player']['match_stats']['deaths'] = 1
        self.assertIsNone(tracker.observe(respawn))
        next_kill = packet(3, 1); next_kill['map']['round'] = 2
        next_kill['player']['match_stats']['deaths'] = 1
        self.assertEqual(tracker.observe(next_kill)['score'], 300)

    def test_custom_headshot_priority_and_missing_file_fallback(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as directory:
            paths = [str(Path(directory) / name) for name in ('normal.png', 'global.gif', 'second.gif')]
            for path in paths: Path(path).write_bytes(b'fixture')
            visual = {'kill_icon_path': paths[0], 'kill_icon_headshot_path': paths[1],
                      'kill_icon_is_advanced': True,
                      'kill_icons_1_5': [{'path': paths[0]}, {'headshot_path': paths[2]}]}
            self.assertEqual(module.select_kill_icon(visual, 2, True), paths[2])
            self.assertEqual(module.select_kill_icon(visual, 1, True), paths[1])
            self.assertEqual(module.select_kill_icon(visual, 2, False), paths[0])
            Path(paths[2]).unlink()
            self.assertEqual(module.select_kill_icon(visual, 2, True), paths[1])
            Path(paths[1]).unlink()
            self.assertEqual(module.select_kill_icon(visual, 2, True), paths[0])

    def test_switch_after_firing_uses_fired_weapon_not_new_active_weapon(self):
        tracker = self.module().KillFeedbackTracker()
        before = packet()
        before['player']['weapons']['weapon_0']['ammo_clip'] = 30
        before['player']['weapons']['weapon_1'] = {'name': 'weapon_knife', 'type': 'Knife', 'state': 'holstered'}
        tracker.observe(before)
        after = packet(1)
        after['player']['weapons'] = {
            'weapon_0': {'name': 'weapon_ak47', 'type': 'Rifle', 'state': 'holstered', 'ammo_clip': 29},
            'weapon_1': {'name': 'weapon_knife', 'type': 'Knife', 'state': 'active'}}
        event = tracker.observe(after)
        self.assertEqual(event['weapon'], 'AK-47')
        self.assertEqual(event['reward'], 300)

    def test_ambiguous_switch_does_not_claim_the_new_active_weapon_killed(self):
        tracker = self.module().KillFeedbackTracker()
        tracker.observe(packet())
        after = packet(1)
        after['player']['weapons'] = {'weapon_1': {'name': 'weapon_knife', 'type': 'Knife', 'state': 'active'}}
        event = tracker.observe(after)
        self.assertEqual(event['weapon'], '')
        self.assertEqual(event['reward'], 300)


if __name__ == '__main__': unittest.main()
