// pwa-badge focus: gives pwa-badge the class and app id of the focused window.
//
// On Wayland, only GNOME Shell knows which window has the focus. This extension exports
// io.github.pwabadge.Focus on /io/github/pwabadge/Focus of the GNOME Shell connection
// (org.gnome.Shell on the session bus): the GetFocus method and the FocusChanged signal.
// It gives the class and app ids of the window (as in a .desktop file StartupWMClass),
// never its title.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const OBJECT_PATH = '/io/github/pwabadge/Focus';
const INTERFACE_XML = `
<node>
  <interface name="io.github.pwabadge.Focus">
    <method name="GetFocus">
      <arg name="ids" type="as" direction="out"/>
    </method>
    <signal name="FocusChanged">
      <arg name="ids" type="as"/>
    </signal>
  </interface>
</node>`;

export default class PwaBadgeFocusExtension extends Extension {
    enable() {
        this._dbus = Gio.DBusExportedObject.wrapJSObject(INTERFACE_XML, this);
        this._dbus.export(Gio.DBus.session, OBJECT_PATH);
        this._focusChangedId = global.display.connect('notify::focus-window', () => {
            this._dbus.emit_signal('FocusChanged', new GLib.Variant('(as)', [this.GetFocus()]));
        });
    }

    disable() {
        global.display.disconnect(this._focusChangedId);
        this._focusChangedId = 0;
        this._dbus.unexport();
        this._dbus = null;
    }

    GetFocus() {
        const window = global.display.focus_window;
        if (!window)
            return [];
        const ids = [
            window.get_wm_class(),
            window.get_wm_class_instance(),
            window.get_gtk_application_id(),
            window.get_sandboxed_app_id(),
        ];
        return [...new Set(ids.filter(id => id))];
    }
}
