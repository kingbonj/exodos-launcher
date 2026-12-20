# SPDX-License-Identifier: GPL-3.0-or-later
"""Persistence, accounting, recovery and concurrent-update regression tests."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from library_state import LibraryState, HISTORY_LIMIT


class LibraryStateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.now = 1000.0
        self.state = LibraryState(self.root, clock=lambda:self.now)

    def test_favorites_ui_and_selection_survive_reopening_without_touching_preferences(self):
        preferences = self.root/'preferences.json'
        preferences.write_text('{"DukeNucl":{"sound":"gravis"}}')
        before = preferences.read_bytes()
        self.assertTrue(self.state.toggle_favorite('Duke!Z'))
        self.state.last_selected = 'Duke!Z'
        self.state.set_ui('window_size',[1100,760])
        reopened = LibraryState(self.root)
        self.assertTrue(reopened.is_favorite('Duke!Z'))
        self.assertEqual(reopened.last_selected,'Duke!Z')
        self.assertEqual(reopened.get_ui('window_size'),[1100,760])
        self.assertEqual(preferences.read_bytes(),before)

    def test_snapshot_matches_saved_summaries_with_one_file_read_and_no_writes(self):
        self.state.set_favorite('Duke!Z',True)
        self.state.set_ui('window',{'width':1100,'filters':['Action','Adventure']})
        self.state.last_selected = 'Duke!Z'
        self.state.record_launch('JazzJack')
        self.state.record_exit('JazzJack',duration_seconds=65)
        self.now += 10
        self.state.record_launch('DukeNucl')
        self.state.record_detach('DukeNucl',duration_seconds=12.5)
        expected = {'favorites':{'Duke!Z'},
                    'summaries':{ident:self.state.summary(ident) for ident in ['JazzJack','DukeNucl']},
                    'ui':{'window':{'width':1100,'filters':['Action','Adventure']},'last_selected':'Duke!Z'}}
        previous = self.state.path.read_bytes()
        modified = self.state.path.stat().st_mtime_ns
        original_read = Path.read_bytes
        with patch('library_state.Path.read_bytes',autospec=True,side_effect=original_read) as read, \
             patch('library_state._atomic_write',side_effect=AssertionError('snapshot wrote state')), \
             patch('library_state._file_lock',side_effect=AssertionError('snapshot created a lock')):
            result = self.state.snapshot()
        read.assert_called_once_with(self.state.path)
        self.assertEqual(result,expected)
        self.assertEqual(self.state.path.read_bytes(),previous)
        self.assertEqual(self.state.path.stat().st_mtime_ns,modified)

    def test_snapshot_returns_independent_nested_data_without_caching_old_values(self):
        self.state.set_favorite('JazzJack',True)
        self.state.record_launch('JazzJack')
        self.state.set_ui('window',{'size':[1100,760]})
        first = self.state.snapshot()
        first['favorites'].clear()
        first['summaries']['JazzJack']['launches'] = -1
        first['ui']['window']['size'][0] = 1
        LibraryState(self.root).set_favorite('DukeNucl',True)
        later = self.state.snapshot()
        self.assertEqual(later['favorites'],{'JazzJack','DukeNucl'})
        self.assertEqual(later['summaries']['JazzJack']['launches'],1)
        self.assertEqual(later['ui']['window']['size'],[1100,760])

    def test_snapshot_of_missing_state_creates_no_directory_or_files(self):
        missing = self.root/'not-created'
        state = LibraryState(missing)
        self.assertEqual(state.snapshot(),{'favorites':set(),'summaries':{},'ui':{}})
        self.assertFalse(missing.exists())

    def test_snapshot_preserves_malformed_and_future_state_until_a_real_mutation(self):
        for damaged in [b'{"favorites": unfinished',b'{"version":999,"ui":{"window":null}}']:
            with self.subTest(damaged=damaged):
                self.state.path.write_bytes(damaged)
                before_recovery = set(self.root.glob('library-recovered-*.json'))
                self.assertEqual(self.state.snapshot(),{'favorites':set(),'summaries':{},'ui':{}})
                self.assertEqual(self.state.path.read_bytes(),damaged)
                self.assertEqual(set(self.root.glob('library-recovered-*.json')),before_recovery)
                # Missing and null are different: intentionally saving a value
                # must still recover the unreadable file before replacing it.
                self.state.set_ui('window',None)
                recovered = set(self.root.glob('library-recovered-*.json')) - before_recovery
                self.assertEqual(len(recovered),1)
                self.assertEqual(recovered.pop().read_bytes(),damaged)
                self.assertIn('window',self.state.snapshot()['ui'])

    def test_recent_order_and_playtime_count_only_completed_sessions_once(self):
        self.state.record_launch('JazzJack')
        self.now += 20
        first = self.state.record_exit('JazzJack')
        self.assertEqual(first['duration_seconds'],20)
        self.assertIsNone(self.state.record_exit('JazzJack'))
        self.state.record_launch('DukeNucl')
        self.now += 10
        self.state.record_exit('DukeNucl',-15,duration_seconds=8.5)
        self.state.record_launch('JazzJack')
        self.assertEqual(self.state.recent_ids(),['JazzJack','DukeNucl'])
        summary = self.state.summary('JazzJack')
        self.assertEqual(summary['launches'],2)
        self.assertEqual(summary['playtime_seconds'],20)
        self.assertTrue(summary['last_played_iso'].endswith('+00:00'))
        self.assertEqual(LibraryState(self.root).summary('JazzJack'),summary)

    def test_stale_unfinished_session_does_not_get_guessed_playtime(self):
        self.state.record_launch('JazzJack')
        self.now += 86400
        self.state.record_launch('JazzJack')
        self.now += 3
        self.state.record_exit('JazzJack')
        self.assertEqual(self.state.summary('JazzJack')['playtime_seconds'],3)
        self.assertEqual([r['status'] for r in self.state.history()],['finished','interrupted'])

    def test_detach_counts_observed_partial_time_without_claiming_game_completion(self):
        self.state.record_launch('JazzJack')
        self.now += 25
        partial = self.state.record_detach('JazzJack')
        self.assertEqual(partial['status'],'detached')
        self.assertIsNone(partial['ended_at'])
        self.assertIsNone(partial['returncode'])
        self.assertEqual(partial['observed_until'],1025)
        self.assertEqual(self.state.summary('JazzJack')['playtime_seconds'],25)
        self.now += 86400
        reopened = LibraryState(self.root,clock=lambda:self.now)
        self.assertEqual(reopened.summary('JazzJack')['playtime_seconds'],25)
        self.assertEqual(reopened.completed_history(),[])
        self.assertIsNone(reopened.record_exit('JazzJack'))
        self.assertIsNone(reopened.record_detach('JazzJack'))
        reopened.record_launch('JazzJack')
        reopened.record_exit('JazzJack',duration_seconds=5)
        self.assertEqual(reopened.summary('JazzJack')['playtime_seconds'],30)
        self.assertEqual(len(reopened.completed_history()),1)

    def test_clock_reversal_cannot_subtract_playtime(self):
        self.state.record_launch('DukeNucl')
        self.now -= 10
        self.state.record_exit('DukeNucl')
        self.assertEqual(self.state.summary('DukeNucl')['playtime_seconds'],0)

    def test_malformed_file_reads_safely_and_is_preserved_before_next_change(self):
        damaged = b'{"favorites": unfinished'
        self.state.path.write_bytes(damaged)
        self.assertFalse(self.state.is_favorite('JazzJack'))
        self.assertEqual(self.state.path.read_bytes(),damaged)
        self.state.set_favorite('JazzJack',True)
        self.assertTrue(self.state.is_favorite('JazzJack'))
        recoveries = list(self.root.glob('library-recovered-*.json'))
        self.assertEqual(len(recoveries),1)
        self.assertEqual(recoveries[0].read_bytes(),damaged)

    def test_invalid_fields_are_ignored_without_crashing(self):
        self.state.path.write_text(json.dumps({'version':1,'favorites':['JazzJack',None,'../bad'],'ui':{'last_selected':['bad']},'totals':{'JazzJack':{'launches':-1,'playtime_seconds':float('nan'),'last_played':1e300}},'history':[None,{'token':False}]}))
        self.assertEqual(self.state.favorites,{'JazzJack'})
        self.assertIsNone(self.state.last_selected)
        self.assertEqual(self.state.summary('JazzJack'),{'launches':0,'playtime_seconds':0.0,'last_played':None,'last_played_iso':None})
        self.assertEqual(self.state.history(),[])

    def test_unhashable_status_huge_integer_and_nested_nonfinite_values_are_safe(self):
        self.state.path.write_text(json.dumps({'version':1,'favorites':['JazzJack'],
            'ui':{'bad':{'nested':[float('nan')]}},
            'totals':{'JazzJack':{'launches':3,'playtime_seconds':10**400,'last_played':10**400}},
            'history':[{'token':'one','game_id':'JazzJack','started_at':1000,'status':['bad']}]}))
        self.assertEqual(self.state.favorites,{'JazzJack'})
        self.assertIsNone(self.state.get_ui('bad'))
        self.assertEqual(self.state.summary('JazzJack')['playtime_seconds'],0)
        self.assertIsNone(self.state.summary('JazzJack')['last_played'])
        self.assertEqual(self.state.history(),[])
        self.state.path.write_text('{"version":1,"ui":{"deep":'+('['*1500)+'0'+(']'*1500)+'}}')
        self.assertEqual(self.state.history(),[])

    def test_nested_ui_settings_are_copied_and_validated(self):
        value={'filters':{'genre':['Action','Adventure']},'size':[1100,760]}
        self.state.set_ui('view',value)
        value['size'][0]=1
        fetched=self.state.get_ui('view')
        fetched['filters']['genre'].append('Other')
        self.assertEqual(self.state.get_ui('view')['size'],[1100,760])
        self.assertEqual(self.state.get_ui('view')['filters']['genre'],['Action','Adventure'])

    def test_unchanged_ui_setting_does_not_replace_the_state_file(self):
        self.state.set_ui('window',{'width':1100,'height':760,'filters':['Action']})
        previous = self.state.path.read_bytes()
        modified = self.state.path.stat().st_mtime_ns
        with patch('library_state._atomic_write',side_effect=AssertionError('no-op wrote state')):
            self.assertIsNone(self.state.set_ui('window',{'filters':['Action'],'height':760,'width':1100}))
        self.assertEqual(self.state.path.read_bytes(),previous)
        self.assertEqual(self.state.path.stat().st_mtime_ns,modified)

    def test_ui_equality_preserves_json_types_including_nested_values(self):
        for value in [True,1,1.0,[False],[0],{'nested':True},{'nested':1}]:
            with self.subTest(value=value):
                self.state.set_ui('typed',value)
                stored = json.loads(self.state.path.read_text())['ui']['typed']
                self.assertEqual(json.dumps(stored),json.dumps(value))

    def test_ui_no_op_check_reads_latest_value_from_other_instances(self):
        self.state.set_ui('filter','all')
        LibraryState(self.root).set_ui('filter','favorites')
        self.state.set_ui('filter','all')
        self.assertEqual(LibraryState(self.root).get_ui('filter'),'all')

    def test_saving_missing_null_setting_still_creates_state(self):
        self.assertIsNone(self.state.get_ui('window'))
        self.state.set_ui('window',None)
        self.assertIn('window',self.state.snapshot()['ui'])
        with patch('library_state._atomic_write',side_effect=AssertionError('no-op wrote state')):
            self.assertIsNone(self.state.set_ui('window',None))

    def test_failed_atomic_replace_keeps_the_previous_state_and_cleans_temporary_file(self):
        self.state.set_favorite('JazzJack',True)
        previous = self.state.path.read_bytes()
        with patch('library_state.os.replace',side_effect=OSError('disk error')):
            with self.assertRaises(OSError):self.state.set_favorite('DukeNucl',True)
        self.assertEqual(self.state.path.read_bytes(),previous)
        self.assertEqual(list(self.root.glob('.library-*.tmp')),[])

    def test_unreadable_existing_state_cannot_be_overwritten_by_a_mutation(self):
        self.state.set_favorite('JazzJack',True)
        self.state.set_ui('filter','all')
        previous = self.state.path.read_bytes()
        with patch('library_state.Path.read_bytes',side_effect=PermissionError('access denied')):
            self.assertEqual(self.state.favorites,set())
            self.assertEqual(self.state.snapshot(),{'favorites':set(),'summaries':{},'ui':{}})
            with self.assertRaises(PermissionError):self.state.set_favorite('DukeNucl',True)
            with self.assertRaises(PermissionError):self.state.set_ui('filter','all')
        self.assertEqual(self.state.path.read_bytes(),previous)
        self.assertEqual(self.state.favorites,{'JazzJack'})
        self.assertEqual(list(self.root.glob('library-recovered-*.json')),[])
        self.assertEqual(list(self.root.glob('.library-*.tmp')),[])

    def test_two_instances_do_not_overwrite_each_others_updates(self):
        second = LibraryState(self.root)
        self.state.set_favorite('JazzJack',True)
        second.set_favorite('DukeNucl',True)
        self.assertEqual(self.state.favorites,{'JazzJack','DukeNucl'})
        threads = [threading.Thread(target=LibraryState(self.root).set_favorite,args=(f'game{i}',True)) for i in range(12)]
        for thread in threads:thread.start()
        for thread in threads:thread.join()
        self.assertEqual(len(self.state.favorites),14)

    def test_history_is_bounded_but_aggregate_playtime_is_not_lost(self):
        for _ in range(HISTORY_LIMIT+2):
            self.state.record_launch('JazzJack')
            self.state.record_exit('JazzJack',duration_seconds=1)
        self.assertEqual(len(self.state.history(HISTORY_LIMIT+10)),HISTORY_LIMIT)
        self.assertEqual(self.state.summary('JazzJack')['launches'],HISTORY_LIMIT+2)
        self.assertEqual(self.state.summary('JazzJack')['playtime_seconds'],HISTORY_LIMIT+2)

    def test_invalid_values_do_not_mutate_history(self):
        for ident in ['', '../game', 'bad\nname']:
            with self.assertRaises(ValueError):self.state.record_launch(ident)
        self.state.record_launch('JazzJack')
        before = self.state.path.read_bytes()
        with self.assertRaises(ValueError):self.state.record_exit('JazzJack',duration_seconds=float('nan'))
        with self.assertRaises(ValueError):self.state.set_ui('window_size',float('inf'))
        self.assertEqual(self.state.path.read_bytes(),before)


if __name__ == '__main__':
    unittest.main()
