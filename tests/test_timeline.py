from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from folding import entry
from history import history_page
from timeline import Timeline, MORE
from protocol import Conversation, ProtocolError
from transcript import TranscriptAdapter


def page(entries, cursor=1, more=True):
    return dict(entries=entries, cursor=cursor, has_more=more)


class TimelineTest(unittest.TestCase):
    def test_empty_live_baseline_still_shows_rest_and_deduplicates_matching_ids(self):
        state = Timeline()
        state.update_live(dict(entries=[]))
        entries = [entry(('t', 'a'), 'You', 'q'), entry(('t', 'b'), 'Kimi', 'answer')]
        state.prepend(page(entries), state.checkpoint())
        self.assertEqual(state.entries(), entries)
        state.update_live(dict(entries=entries))
        self.assertEqual(state.entries(), entries)
        state.update_live(dict(entries=[]))
        self.assertEqual(state.entries(), entries)
        state.prepend(page([entry(('old', 'a'), 'You', 'old')], 0, False), {})
        self.assertEqual([e['id'] for e in state.entries()], [('old', 'a'), ('t', 'a'), ('t', 'b')])
        self.assertEqual(state.snapshot({})['entries'][0]['id'], MORE)

    def test_late_history_response_cannot_overwrite_newer_live_delta(self):
        state = Timeline()
        state.update_live(dict(entries=[entry(('t', 'a'), 'Kimi', 'before')]))
        checkpoint = state.checkpoint()
        state.update_live(dict(entries=[entry(('t', 'a'), 'Kimi', 'before plus delta')]))
        state.prepend(page([entry(('t', 'a'), 'Kimi', 'before')]), checkpoint)
        self.assertEqual(state.entries()[0]['text'], 'before plus delta')
        state.update_live(dict(entries=[], removed_turns=['t']))
        self.assertFalse(state.entries())

    def test_complete_rest_body_survives_truncated_live_and_stalled_cursor_is_rejected(self):
        state = Timeline()
        state.update_live(dict(entries=[entry(('t', 'a'), 'Kimi', 'prefix', clipped=True)]))
        state.prepend(page([entry(('t', 'a'), 'Kimi', 'prefix full body')]), state.checkpoint())
        self.assertEqual(state.entries()[0]['text'], 'prefix full body')
        with self.assertRaises(ProtocolError):
            state.prepend(page([], 1), {})
        before = state.entries()
        with patch('timeline.MAX_HISTORY_ITEMS', 96), self.assertRaises(ProtocolError):
            state.prepend(page([entry(('old', 'a'), 'Kimi', 'old')], 0), {})
        self.assertTrue(state.full)
        self.assertEqual(state.entries(), before)

    def test_lazy_hydration_replaces_a_live_item_without_advancing_history_cursor(self):
        state = Timeline()
        state.update_live(dict(entries=[entry(('t', 'live'), 'Kimi', 'prefix', clipped=True)]))
        state.prepend(page([entry(('t', 'old'), 'Kimi', 'old')], 0, False), {})
        cursor = state.cursor
        self.assertTrue(state.hydrate(entry(('t', 'live'), 'Kimi', 'complete body')))
        self.assertEqual(state.cursor, cursor)
        self.assertEqual([item['text'] for item in state.entries()], ['old', 'complete body'])
        self.assertFalse(state.hydrate(entry(('t', 'live'), 'Kimi', 'shorter body')))

    def test_old_rest_and_live_share_ids_hide_system_and_do_not_import_approval(self):
        turn = dict(kind='turn', turnId='t', ordinal=1, state='completed', prompt='hello', steps=[dict(stepId='s', frames=[
            dict(frameId='u', kind='text', role='user', text='hello'),
            dict(frameId='a', kind='text', role='assistant', text='reply'),
            dict(frameId='n', kind='notice', message='internal')])])
        marker = dict(kind='marker', markerId='m', marker='internal', payload='hidden')
        model = Conversation('session')
        TranscriptAdapter(model).reset(dict(items=[turn, marker]))
        history = history_page(dict(agent_id='main', items=[turn, marker], has_more=False,
                                    interactions=[dict(kind='approval')]), 'transcript')
        self.assertEqual(model.snapshot()['entries'], history['entries'])
        self.assertEqual(len(history['entries']), 2)
        self.assertNotIn('internal', model.snapshot()['text'])
        self.assertFalse(model.interactions)

    def test_activity_busy_thinking_work_wait_stop_disconnect_and_meta(self):
        model = Conversation('s')
        model.apply(dict(type='turns', session_id='s', agent_id='main', turns=[]))
        self.assertEqual(model.activity(), 'unknown')
        model.runtime_status(dict(busy=False))
        self.assertEqual(model.activity(), 'stopped')
        model.running_state(True, 'thinking')
        self.assertEqual(model.activity(), 'thinking')
        model.running_state(True, 'working')
        self.assertEqual(model.activity(), 'working')
        model.interactions['a'] = dict(kind='approval')
        self.assertEqual(model.activity(), 'waiting')
        model.interactions.clear()
        adapter = TranscriptAdapter(model)
        adapter.apply(dict(type='transcript.ops', payload=dict(agent_id='main', seq=1, ops=[
            dict(op='meta.merge', meta=dict(agent=dict(phase=dict(kind='ended'))))])))
        self.assertEqual(model.activity(), 'stopped')
        model.runtime_status(dict(busy=True))  # Background work with an idle main agent.
        self.assertEqual(model.activity(), 'working')
        model.disconnected()
        self.assertEqual(model.activity(), 'disconnected')
        model.apply(dict(type='turns', session_id='s', agent_id='main', turns=[]))
        self.assertEqual(model.activity(), 'unknown')

    def test_system_turn_messages_are_hidden_in_snapshot_and_stream(self):
        model = Conversation('s')
        base = dict(session_id='s', agent_id='main')
        model.apply(dict(base, type='turns', turns=[dict(turn_id='sys', ordinal=1, kind='system', status='ended',
            items=[dict(item_id='a', type='assistant_message', text='internal')])]))
        self.assertFalse(model.snapshot()['entries'])
        model.apply(dict(base, type='turn.started', turn=dict(turn_id='sys2', kind='system')))
        model.apply(dict(base, type='item.started', turn_id='sys2', item=dict(item_id='a', type='assistant_message', text='internal')))
        self.assertFalse(model.snapshot()['entries'])
