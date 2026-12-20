# SPDX-License-Identifier: GPL-3.0-or-later
"""Isolated exact-process X11 routing checks; no desktop or game is touched."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import session_window as windows


class XError(Exception): pass
class DisplayError(Exception): pass
class ConnectionClosedError(Exception): pass


class Process:
    pid=1200
    code=None
    def poll(self):return self.code


class Window:
    def __init__(self, identifier, connection, pid=None, wm_class=('dosbox','dosbox')):
        self.id=identifier
        self.connection=connection
        self.properties={}
        if pid is not None:self.properties['_NET_WM_PID']=[pid]
        self.wm_class=wm_class
        self.protocols=['WM_DELETE_WINDOW']
        self.mapped=False
        self.events=[]
        self.parent=None

    def get_full_property(self,atom,type):
        value=self.properties.get(atom)
        return SimpleNamespace(format=32,value=value) if value is not None else None

    def get_wm_class(self):return self.wm_class
    def get_attributes(self):return SimpleNamespace(override_redirect=False)
    def get_wm_protocols(self):return self.protocols
    def query_tree(self):return SimpleNamespace(parent=self.parent)
    def map(self,onerror=None):
        self.mapped=True
        if self.connection.destroy_on_request:onerror(XError('gone'),None)
    def send_event(self,event,event_mask=0,onerror=None):
        self.events.append(event)
        if event.client_type=='_NET_ACTIVE_WINDOW' and self.connection.accept_focus:
            self.properties['_NET_ACTIVE_WINDOW']=[event.window.id]
            self.connection.focus=event.window
        if event.client_type=='_NET_CURRENT_DESKTOP':
            self.properties['_NET_CURRENT_DESKTOP']=[event.data[1][0]]


class Display:
    def __init__(self):
        self.closed=False
        self.accept_focus=True
        self.destroy_on_request=False
        self.root=Window(10,self,wm_class=())
        self.game=Window(21,self,1200)
        self.other=Window(22,self,1300)
        self.resources={21:self.game,22:self.other}
        self.root.properties.update({'_NET_CLIENT_LIST':[21,22],'_NET_ACTIVE_WINDOW':[22],'_NET_CURRENT_DESKTOP':[0]})
        self.focus=self.other
    def screen(self):return SimpleNamespace(root=self.root)
    def intern_atom(self,name):return name
    def create_resource_object(self,kind,identifier):
        if identifier not in self.resources:raise XError('destroyed')
        return self.resources[identifier]
    def get_input_focus(self):return SimpleNamespace(focus=self.focus)
    def sync(self):pass
    def close(self):self.closed=True


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.display=Display()
        constants=SimpleNamespace(AnyPropertyType=0,SubstructureRedirectMask=1,SubstructureNotifyMask=2)
        protocol=SimpleNamespace(event=SimpleNamespace(ClientMessage=lambda **values:SimpleNamespace(**values)))
        errors=SimpleNamespace(XError=XError,DisplayError=DisplayError,ConnectionClosedError=ConnectionClosedError)
        self.library=(constants,SimpleNamespace(Display=lambda name:self.display),errors,protocol)
        self.identity=patch('session_window._verify_process',return_value=1200)
        self.imports=patch('session_window._load_xlib',return_value=self.library)
        self.identity.start();self.imports.start()
    def tearDown(self):self.identity.stop();self.imports.stop()

    def test_focus_uses_pid_and_class_not_another_dosbox(self):
        self.display.game.properties['_NET_WM_DESKTOP']=[2]
        identifier=windows.focus_process(Process(),display_name=':test',timestamp=99)
        self.assertEqual(identifier,21)
        self.assertTrue(self.display.game.mapped)
        self.assertFalse(self.display.other.mapped)
        self.assertEqual(self.display.focus,self.display.game)
        self.assertEqual(self.display.root.properties['_NET_CURRENT_DESKTOP'],[2])
        activation=[e for e in self.display.root.events if e.client_type=='_NET_ACTIVE_WINDOW'][0]
        self.assertIs(activation.window,self.display.game)
        self.assertEqual(activation.data[1][:2],[2,99])
        self.assertTrue(self.display.closed)

    def test_same_pid_wrong_class_is_not_a_match(self):
        self.display.game.wm_class=('firefox','Firefox')
        with self.assertRaisesRegex(windows.FocusError,'not ready'):
            windows.focus_process(Process(),display_name=':test')
        self.assertFalse(self.display.game.mapped)
        self.assertFalse(self.display.root.events)
        self.assertTrue(self.display.closed)

    def test_ambiguous_matching_windows_are_refused(self):
        self.display.other.properties['_NET_WM_PID']=[1200]
        with self.assertRaisesRegex(windows.FocusError,'several DOSBox windows'):
            windows.focus_process(Process(),display_name=':test')
        self.assertFalse(self.display.root.events)
        self.assertFalse(self.display.other.mapped)

    def test_destroyed_unrelated_client_is_ignored(self):
        self.display.root.properties['_NET_CLIENT_LIST']=[9999,21,22]
        self.assertEqual(windows.focus_process(Process(),display_name=':test'),21)

    def test_window_destroyed_during_request_reports_failure(self):
        self.display.destroy_on_request=True
        with self.assertRaisesRegex(windows.FocusError,'closed before'):
            windows.focus_process(Process(),display_name=':test')
        self.assertFalse(self.display.other.events)

    def test_focus_refusal_never_forces_another_window(self):
        self.display.accept_focus=False
        with self.assertRaisesRegex(windows.FocusError,'did not activate'):
            windows.focus_process(Process(),display_name=':test',timeout=0)
        self.assertIs(self.display.focus,self.display.other)
        self.assertFalse(self.display.other.mapped)

    def test_close_goes_only_to_verified_client_without_focusing_it(self):
        self.assertEqual(windows.request_close(Process(),display_name=':test'),21)
        self.assertFalse(self.display.root.events)
        self.assertFalse(self.display.game.mapped)
        self.assertIs(self.display.focus,self.display.other)
        self.assertEqual(len(self.display.game.events),1)
        event=self.display.game.events[0]
        self.assertIs(event.window,self.display.game)
        self.assertEqual(event.client_type,'WM_PROTOCOLS')
        self.assertEqual(event.data[1][0],'WM_DELETE_WINDOW')
        self.assertFalse(self.display.other.events)

    def test_close_requires_advertised_delete_protocol(self):
        self.display.game.protocols=[]
        with self.assertRaisesRegex(windows.FocusError,'does not support'):
            windows.request_close(Process(),display_name=':test')
        self.assertFalse(self.display.game.events)

    def test_missing_window_manager_is_clear_failure(self):
        self.display.root.properties.pop('_NET_CLIENT_LIST')
        with self.assertRaisesRegex(windows.FocusError,'window manager'):
            windows.focus_process(Process(),display_name=':test')

    def test_display_connection_failure_is_focus_error(self):
        def unavailable(name):raise DisplayError('cannot connect')
        self.library[1].Display=unavailable
        with self.assertRaises(windows.FocusError):
            windows.focus_process(Process(),display_name=':test')

    def test_desktop_disconnect_is_focus_error_even_when_close_also_fails(self):
        def disconnected():raise ConnectionClosedError('server')
        self.display.sync=disconnected
        self.display.close=disconnected
        with self.assertRaisesRegex(windows.FocusError,'no longer available'):
            windows.focus_process(Process(),display_name=':test')

    def test_focus_can_belong_to_target_child_window(self):
        child=Window(23,self.display,wm_class=())
        child.parent=self.display.game
        self.display.game.mapped=True
        self.display.focus=child
        self.display.accept_focus=False
        self.display.root.properties['_NET_ACTIVE_WINDOW']=[21]
        self.assertEqual(windows.focus_process(Process(),display_name=':test'),21)


class IdentityTests(unittest.TestCase):
    def test_exited_child_is_refused_before_importing_xlib(self):
        process=Process();process.code=0
        with patch('session_window._load_xlib') as load:
            with self.assertRaisesRegex(windows.FocusError,'already closed'):
                windows.focus_process(process,display_name=':test')
            load.assert_not_called()

    def test_process_owner_and_executable_are_verified(self):
        with patch('session_window.os.getuid',return_value=1000,create=True),patch('session_window.Path.stat',return_value=SimpleNamespace(st_uid=1000)),patch('session_window.Path.readlink',return_value=Path('/usr/bin/dosbox')):
            self.assertEqual(windows._verify_process(Process()),1200)
        with patch('session_window.os.getuid',return_value=1000,create=True),patch('session_window.Path.stat',return_value=SimpleNamespace(st_uid=1001)):
            with self.assertRaisesRegex(windows.FocusError,'another user'):
                windows._verify_process(Process())
        with patch('session_window.os.getuid',return_value=1000,create=True),patch('session_window.Path.stat',return_value=SimpleNamespace(st_uid=1000)),patch('session_window.Path.readlink',return_value=Path('/usr/bin/other')):
            with self.assertRaisesRegex(windows.FocusError,'not the managed DOSBox'):
                windows._verify_process(Process())


if __name__=='__main__':unittest.main()
