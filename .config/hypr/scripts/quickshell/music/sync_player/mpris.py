"""MPRIS2 export for playerctl, media keys and the existing Quickshell top bar."""
import hashlib
import os
import subprocess
import threading
import time
from pathlib import Path

from gi.repository import Gio, GLib

PATH = '/org/mpris/MediaPlayer2'
PLAYER = 'org.mpris.MediaPlayer2.Player'
ROOT = 'org.mpris.MediaPlayer2'
XML = '''<node>
<interface name="org.mpris.MediaPlayer2">
 <method name="Raise"/><method name="Quit"/>
 <property name="CanQuit" type="b" access="read"/><property name="CanRaise" type="b" access="read"/>
 <property name="HasTrackList" type="b" access="read"/><property name="Identity" type="s" access="read"/>
 <property name="DesktopEntry" type="s" access="read"/>
 <property name="SupportedUriSchemes" type="as" access="read"/><property name="SupportedMimeTypes" type="as" access="read"/>
</interface>
<interface name="org.mpris.MediaPlayer2.Player">
 <method name="Next"/><method name="Previous"/><method name="Pause"/><method name="PlayPause"/><method name="Stop"/><method name="Play"/>
 <method name="Seek"><arg name="Offset" type="x" direction="in"/></method>
 <method name="SetPosition"><arg name="TrackId" type="o" direction="in"/><arg name="Position" type="x" direction="in"/></method>
 <method name="OpenUri"><arg name="Uri" type="s" direction="in"/></method>
 <signal name="Seeked"><arg name="Position" type="x"/></signal>
 <property name="PlaybackStatus" type="s" access="read"/>
 <property name="LoopStatus" type="s" access="readwrite"/><property name="Rate" type="d" access="readwrite"/>
 <property name="Shuffle" type="b" access="readwrite"/><property name="Metadata" type="a{sv}" access="read"/>
 <property name="Volume" type="d" access="readwrite"/><property name="Position" type="x" access="read"/>
 <property name="MinimumRate" type="d" access="read"/><property name="MaximumRate" type="d" access="read"/>
 <property name="CanGoNext" type="b" access="read"/><property name="CanGoPrevious" type="b" access="read"/>
 <property name="CanPlay" type="b" access="read"/><property name="CanPause" type="b" access="read"/>
 <property name="CanSeek" type="b" access="read"/><property name="CanControl" type="b" access="read"/>
</interface></node>'''


def track_path(key):
    return '/org/quickshell/music/t'+hashlib.sha256(key.encode()).hexdigest()


class Mpris:
    def __init__(self, engine):
        self.engine = engine
        self.connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.loop = GLib.MainLoop()
        self.ids = []
        self.last = {}
        self.last_position = 0
        self.last_time = time.monotonic()
        for interface in Gio.DBusNodeInfo.new_for_xml(XML).interfaces:
            self.ids.append(self.connection.register_object(PATH, interface, self.call, self.get, self.set))
        name = os.environ.get('QS_MUSIC_MPRIS_NAME', 'org.mpris.MediaPlayer2.quickshell_music')
        self.owner = Gio.bus_own_name_on_connection(self.connection, name, Gio.BusNameOwnerFlags.NONE, None, None)
        self.timer = GLib.timeout_add(500, self.update)

    def start(self):
        threading.Thread(target=self.loop.run, name='music-dbus', daemon=True).start()

    def values(self):
        with self.engine.lock:
            engine = self.engine
            track = engine.store.get('tracks', engine.queue.current) if engine.queue.current else None
            metadata = {}
            if track:
                metadata = {'mpris:trackid': GLib.Variant('o', track_path(track['id'])),
                            'mpris:length': GLib.Variant('x', int(engine.duration*1000000)),
                            'xesam:title': GLib.Variant('s', track['name']),
                            'xesam:artist': GLib.Variant('as', [track.get('artist') or '']),
                            'xesam:album': GLib.Variant('s', track.get('album') or '')}
                if track.get('art'):
                    metadata['mpris:artUrl'] = GLib.Variant('s', track['art'])
                if track.get('path'):
                    metadata['xesam:url'] = GLib.Variant('s', Path(track['path']).as_uri())
            can_play = bool(track)
            return {'PlaybackStatus': GLib.Variant('s', engine.status),
                    'LoopStatus': GLib.Variant('s', {'sequential': 'None', 'shuffle': 'Playlist', 'repeat_one': 'Track'}[engine.queue.mode]),
                    'Shuffle': GLib.Variant('b', engine.queue.mode == 'shuffle'),
                    'Rate': GLib.Variant('d', 1.), 'MinimumRate': GLib.Variant('d', 1.), 'MaximumRate': GLib.Variant('d', 1.),
                    'Metadata': GLib.Variant('a{sv}', metadata), 'Volume': GLib.Variant('d', float(engine.volume)),
                    'Position': GLib.Variant('x', int(engine.position*1000000)),
                    'CanGoNext': GLib.Variant('b', bool(engine.queue.ids)), 'CanGoPrevious': GLib.Variant('b', bool(engine.queue.ids)),
                    'CanPlay': GLib.Variant('b', can_play), 'CanPause': GLib.Variant('b', can_play),
                    'CanSeek': GLib.Variant('b', bool(engine.loaded and engine.duration > 0)), 'CanControl': GLib.Variant('b', True)}

    def get(self, connection, sender, path, interface, name):
        if interface == PLAYER:
            return self.values().get(name)
        root = {'CanQuit': GLib.Variant('b', False), 'CanRaise': GLib.Variant('b', True),
                'HasTrackList': GLib.Variant('b', False), 'Identity': GLib.Variant('s', 'Music Sync'),
                'DesktopEntry': GLib.Variant('s', 'quickshell-music'),
                'SupportedUriSchemes': GLib.Variant('as', []), 'SupportedMimeTypes': GLib.Variant('as', [])}
        return root.get(name)

    def set(self, connection, sender, path, interface, name, value):
        if interface != PLAYER:
            return False
        value = value.unpack()
        if name == 'Volume':
            self.engine.submit(dict(action='volume', value=value))
        elif name == 'Shuffle':
            self.engine.submit(dict(action='mode', value='shuffle' if value else 'sequential'))
        elif name == 'LoopStatus' and value in ('None', 'Track', 'Playlist'):
            self.engine.submit(dict(action='mode', value={'None': 'sequential', 'Track': 'repeat_one', 'Playlist': 'shuffle'}[value]))
        elif name == 'Rate' and value == 1:
            pass
        else:
            return False
        return True

    def call(self, connection, sender, path, interface, method, parameters, invocation):
        actions = {'Next': 'next', 'Previous': 'previous', 'Pause': 'pause', 'PlayPause': 'toggle', 'Play': 'resume', 'Stop': 'stop'}
        if method in actions:
            self.engine.submit(dict(action=actions[method]))
        elif method == 'Seek':
            self.engine.submit(dict(action='seek', position=self.engine.position+parameters.unpack()[0]/1000000))
        elif method == 'SetPosition':
            track, position = parameters.unpack()
            if self.engine.queue.current and track == track_path(self.engine.queue.current):
                self.engine.submit(dict(action='seek', position=position/1000000))
        elif method == 'Raise':
            script = Path(os.environ.get('XDG_CONFIG_HOME', Path.home()/'.config'))/'hypr/scripts/qs_manager.sh'
            subprocess.Popen(['bash', str(script), 'open', 'music'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif method in ('OpenUri', 'Quit'):
            invocation.return_dbus_error('org.mpris.MediaPlayer2.Error.NotSupported', 'Используйте импорт в окне Music Sync')
            return
        invocation.return_value(GLib.Variant('()', ()))

    def update(self):
        if self.engine.closed:
            return False
        values = self.values()
        changed = {key: value for key, value in values.items() if key != 'Position' and self.last.get(key) != value}
        if changed:
            self.connection.emit_signal(None, PATH, 'org.freedesktop.DBus.Properties', 'PropertiesChanged',
                                        GLib.Variant('(sa{sv}as)', (PLAYER, changed, [])))
        position, now = self.engine.position, time.monotonic()
        if abs(position-self.last_position) > now-self.last_time+2:
            self.connection.emit_signal(None, PATH, PLAYER, 'Seeked', GLib.Variant('(x)', (int(position*1000000),)))
        self.last, self.last_position, self.last_time = values, position, now
        return True

    def close(self):
        GLib.source_remove(self.timer)
        Gio.bus_unown_name(self.owner)
        for registration in self.ids:
            self.connection.unregister_object(registration)
        self.loop.quit()
