"""What people type, and the files made from it. Run: python3 -m unittest discover tests"""
import builtins, json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

TMP = Path(tempfile.mkdtemp())
os.environ["SCANNER_DIR"], os.environ["USB_SYS"] = str(TMP), str(TMP / "usb")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import setup as S


class Parsing(unittest.TestCase):
    def test_freqs(self):
        self.assertEqual(S.parse_freqs("770.10625, 770.35625"), ([], [770.10625, 770.35625]))
        self.assertEqual(S.parse_freqs("016 (10) North County 770.10625c 770.35625a 774.1 774.35"), ([770.10625, 770.35625], [774.1, 774.35]))
        self.assertEqual(S.parse_freqs("851037500 0x1a0 12"), ([], [851.0375]))
        self.assertEqual(S.parse_freqs("nothing"), ([], []))

    def test_radioreference_csv(self):
        rows, bad, every = S.parse_talkgroups('"Decimal","Hex","Alpha Tag","Mode","Description","Tag","Category"\n'
            '"1201","925","FD East","T","Fire, East","Fire Dispatch","Fire"\n"99","63","Narc","TE","","Law","Police"\n', "X")
        self.assertEqual([(r["tgid"], r["name"], r["group"], S.encrypted(r)) for r in rows], [(1201, "FD East", "Fire", False), (99, "Narc", "Police", True)])
        self.assertFalse(bad or every)

    def test_pasted_table(self):
        rows, bad, _ = S.parse_talkgroups("DEC\tHEX\tMode\tAlpha Tag\tDescription\tTag\n285\t11d\tD\tCentral PD 1\tPolice Dispatch\tLaw\n Online \n"
            "[Fire]\n286\t11e\tDe\tCentral FD\tFire\tFire\n287 11f D Spaces Name", "Town")
        self.assertEqual([(r["tgid"], r["name"], r["group"]) for r in rows], [(285, "Central PD 1", "Town"), (286, "Central FD", "Fire"), (287, "Spaces Name", "Fire")])
        self.assertFalse(S.encrypted(rows[1]))
        self.assertFalse(bad)

    def test_typed(self):
        rows, bad, every = S.parse_talkgroups("10 10-33 Tac\n1234, County Fire\n1235\n65535 all\nhello\n70000 too big", "Town")
        self.assertEqual([(r["tgid"], r["name"]) for r in rows], [(10, "10-33 Tac"), (1234, "County Fire"), (1235, "TG 1235")])
        self.assertTrue(every)
        self.assertEqual(bad, ["hello", "70000 too big"])

    def test_names_cannot_break_settings_files(self):
        self.assertEqual(S.clean('a"$(rm -rf ~)`x`;|\\,\tCaf\u00e9'), "a (rm -rf ) x Cafe")


class Building(unittest.TestCase):
    def wizard(self, *answers):
        it = iter(answers)
        with mock.patch.object(builtins, "input", lambda *a: next(it)), mock.patch.object(builtins, "print"):
            S.wizard()
        self.assertEqual(list(it), [], "answers left over")

    def setUp(self):
        import shutil
        for n in ("config", "systems", "sites", "usb"):
            shutil.rmtree(TMP / n, ignore_errors=True)
        (TMP / "op25.conf").unlink(missing_ok=True)

    def usb(self, *devs):
        for i, (v, p, s) in enumerate(devs):
            d = TMP / "usb" / str(i); d.mkdir(parents=True)
            (d / "idVendor").write_text(v); (d / "idProduct").write_text(p); (d / "serial").write_text(s)

    def data(self, name):
        return (TMP / "systems/my" / name).read_text()

    def test_first_time_then_second_system(self):
        self.wizard("County", "1", "770.10625 770.35625", "774.1", "1", "[Fire]", "1 Fire A", "[Police]", "2 PD", "done", "1", "n")
        conf = (TMP / "op25.conf").read_text()
        self.assertIn('TUNER_SYSTEM="county"', conf); self.assertIn('SITE_GROUPS="Fire,Police"', conf); self.assertIn('SDR_ARGS="rtl=0"', conf)
        self.assertIn('"770.10625,770.35625"', self.data("trunk-county.tsv"))
        self.assertEqual(self.data("tg-county-play.tsv"), "1\n2\n")
        self.assertFalse(json.loads(self.data("toggles.json"))["county"])
        # a second one with the same group name, everything on; two sticks plugged in, use both
        self.usb(("0bda", "2838", "00000001"), ("0bda", "2838", "00000001"))
        self.wizard("2", "City", "1", "851.0125c 852.5", "1", "[Fire]", "3 City FD", "done", "2", "1", "y")
        ch = json.loads(self.data("choices.json"))
        self.assertEqual(ch["systems"]["city"]["groups"], ["Fire (City)"])
        self.assertEqual(len(ch["tuners"]), 2)
        self.assertIn('SDR_ARGS="rtl=1"', (TMP / "sites/tuner2.conf").read_text())
        self.assertIn('TUNER_SYSTEM="city"', (TMP / "sites/tuner2.conf").read_text())
        self.assertTrue(self.data("tg-city-play.tsv").startswith("#"))
        # remove the first
        self.wizard("4", "1", "y", "1")
        self.assertIn('TUNER_SYSTEM="city"', (TMP / "op25.conf").read_text())
        self.assertFalse((TMP / "sites/tuner2.conf").exists())
        self.assertFalse((TMP / "systems/my/trunk-county.tsv").exists())

    def test_everything_and_single_channel(self):
        (TMP / "config").mkdir(); (TMP / "config/radio").write_text("sdrplay\n")
        self.usb(("1df7", "3020", ""))
        self.wizard("Power Co", "1", "857.1125", "", "3", "y", "Sheriff", "2", "155.505", "n", "y")
        ch = json.loads(self.data("choices.json"))["systems"]
        self.assertTrue(ch["power-co"]["play_all"]); self.assertEqual(ch["sheriff"]["conv_freq"], "155505000")
        self.assertIn("mode=MA", (TMP / "op25.conf").read_text()); self.assertIn("mode=SL", (TMP / "sites/tuner2.conf").read_text())
        self.assertIn('GAIN_MODE="0"', (TMP / "op25.conf").read_text())

    def test_page_switch_survives_a_rebuild(self):
        self.wizard("County", "1", "770.10625", "", "1", "1 A", "done", "1", "n")
        (TMP / "systems/my/toggles.json").write_text('{"county": true}')
        S.build()
        self.assertTrue(json.loads(self.data("toggles.json"))["county"])

    def test_bad_answers_are_asked_again(self):
        self.wizard("", "County", "9", "1", "abc", "77.5", "n", "770.10625", "", "2", "/nope.csv", "1", "junk", "done", "1", "5 A", "done", "1", "n")
        self.assertEqual(self.data("tg-county-play.tsv"), "5\n")


    def test_group_named_like_another_system(self):
        self.usb(("0bda", "2838", "1"))
        self.wizard("County", "1", "770.10625", "", "1", "[City]", "1 A", "done", "1", "n")
        cfg = S.load()
        cfg["systems"]["city"] = dict(cfg["systems"]["county"], name="City")
        S.save(cfg)
        S.tg_file("city").write_text("tgid,name,group\n2,B,City\n")
        S.build()
        choices = self.data("choices.json")
        self.assertIn("City (County)", choices)
        self.assertNotIn("City (City)", choices)

    def test_tune_corrects_frequency_during_calls(self):
        """The right correction is kept even if calls were pulling the message rate down while it was tried."""
        self.usb(("0bda", "2838", "1"))
        self.wizard("County", "1", "770.10625", "", "1", "1 A", "done", "1", "n")

        def measure(tuner, extra=0):
            ppm = S.load()["ppm"][0]
            return (28 if ppm == 0 else 9), -3800 - 770 * ppm, 770106250
        with mock.patch.object(S, "measure", measure), mock.patch.object(S, "restart"), mock.patch.object(builtins, "print"):
            S.tune()
        self.assertEqual(S.load()["ppm"][0], -5)


if __name__ == "__main__":
    unittest.main()
