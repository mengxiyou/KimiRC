from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from session_options import SessionOptions, options_data, config_patch, status_values
from protocol import ProtocolError


CATALOG = dict(items=[
    dict(model='reasoner', capabilities=['always_thinking'], support_efforts=['low', 'high', 'max'], default_effort='high'),
    dict(model='plain'),
    dict(model='boolean', capabilities=['thinking']),
    dict(model='flexible', capabilities=['thinking'], support_efforts=['low', 'high']),
])


class SessionOptionsTest(unittest.TestCase):
    def test_capabilities_defaults_and_model_switch(self):
        options = SessionOptions(options_data(CATALOG, dict(default_model='reasoner', thinking=dict(effort='max'))))
        self.assertEqual(options.values, dict(model='reasoner', thinking='max', permission_mode='manual'))
        self.assertEqual(options.choices('thinking'), ['low', 'high', 'max'])
        options.select('model', 'plain')
        self.assertEqual(options.values['thinking'], 'off')
        self.assertEqual(options.choices('thinking'), ['off'])
        options.select('model', 'reasoner')
        self.assertEqual(options.values['thinking'], 'high')
        options.select('model', 'boolean')
        self.assertEqual(options.choices('thinking'), ['off', 'on'])
        self.assertEqual(options.values['thinking'], 'on')
        options.select('model', 'flexible')
        self.assertEqual(options.choices('thinking'), ['off', 'low', 'high'])
        with self.assertRaises(ProtocolError):
            options.select('thinking', 'max')

    def test_existing_status_preserved_including_retired_model_and_effort(self):
        for model, thinking in [('retired', 'custom'), ('reasoner', 'custom')]:
            options = SessionOptions(options_data(CATALOG, {}, dict(model=model, thinking_level=thinking, permission='auto')))
            self.assertEqual(options.values, dict(model=model, thinking=thinking, permission_mode='auto'))
            self.assertEqual(options.patch(), {})
            self.assertIn(thinking, options.choices('thinking'))

    def test_patch_only_selected_session_fields_and_model_keeps_thinking(self):
        options = SessionOptions(options_data(CATALOG, {}))
        options.select('permission_mode', 'yolo')
        self.assertEqual(options.patch(), dict(permission_mode='yolo'))
        options.select('permission_mode', 'manual')
        options.select('model', 'flexible')
        self.assertEqual(options.patch(), dict(model='flexible', thinking='high'))
        with self.assertRaises(ProtocolError):
            options.validate(dict(options.values, instructions='not allowed'))
        with self.assertRaises(ProtocolError):
            options.validate(dict(model='plain', thinking='high', permission_mode='manual'))

    def test_last_defaults_apply_only_available_remote_values(self):
        options = SessionOptions(options_data(CATALOG, {}))
        options.apply_last(dict(model='flexible', thinking='high', permission_mode='yolo', display_mode='detailed'))
        self.assertEqual(options.values, dict(model='flexible', thinking='high', permission_mode='yolo'))
        options.apply_last(dict(model='retired', thinking='custom', permission_mode='invalid'))
        self.assertEqual(options.values, dict(model='flexible', thinking='high', permission_mode='yolo'))

    def test_invalid_or_unbounded_remote_fields_fail_closed(self):
        for value in [dict(permission_mode='yes'), dict(model='x\nsecret'), dict(thinking=42), dict(yolo=True)]:
            with self.assertRaises(ProtocolError):
                config_patch(value)
        for catalog in [dict(items=[]), dict(items=CATALOG['items'] * 40),
                        dict(items=[CATALOG['items'][0]] * 2),
                        dict(items=[dict(model='bad', support_efforts=[None])])]:
            with self.assertRaises(ProtocolError):
                options_data(catalog, {})
        with self.assertRaises(ProtocolError):
            status_values(dict(model='reasoner'))
