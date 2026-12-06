

def test_a_settings_box_may_hold_a_read_only_checkbox():
    from pokepod.application.plugins.loader import load
    from pokepod.plugin_api import SettingField, Manifest

    class P:
        manifest = Manifest(name="a/b", version="0.1.0", api=">=0.1,<0.2", source="https://x.test/p", provides=())

        def register(self, host):
            host.settings_box("box", "Box", [SettingField("only_mine", "Only mine", "checkbox", readonly=True)],
                              save=lambda v: "", values=lambda: {})

    report = load([("a/b", P())], enabled=["a/b"])
    assert not report.rejected
