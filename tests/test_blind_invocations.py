from pathlib import Path
import sys, unittest, tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import blind_invocations as blind


class BlindTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "trial"
        self.roots = (ROOT, ROOT)
        with patch.object(blind.secrets, "token_hex", return_value="dedicated-fixture"):
            blind.prepare(self.roots, self.out)
        self.cases, _ = blind.inputs(self.roots)
        self.packs = list(blind.packets(self.roots, self.cases, "dedicated-fixture"))

    def answer(self, name, file, values):
        sub = self.out / name
        ticket = blind.read(sub / "packet.json")["ticket"]
        (sub / file).write_bytes(blind.encode({"ticket": ticket, "answers": values}))

    def fill(self):
        for name, arm, reverse, ids, body, modes in self.packs:
            if modes:
                selected = {k: self.cases[i]["should_trigger"] for k, i in ids.items()}
                self.answer(name, "select.json", selected)
                self.answer(name, "route.json",
                            {k: self.cases[i]["expected_entry"] for k, i in ids.items() if selected[k]})
            else:
                # Holding a side fixed flips the winner. Following an identity does not.
                first = ["L", "R"][arm]
                choices = ["L", first, "=", "=" if name == "q0" else "R"]
                self.answer(name, "judge.json", {k: choices[int(k)-1] if int(k) <= 4 else "=" for k in ids})

    def test_disclosure_and_counterbalancing(self):
        self.assertEqual(len({p[4]["ticket"] for p in self.packs}), 6)
        for name, _, _, ids, packet, _ in self.packs:
            self.assertEqual(set(packet), {"name", "ticket", "requests"} |
                             ({"description"} if name[0] == "p" else {"L", "R"}))
            self.assertEqual(packet["requests"], {k: self.cases[i]["prompt"] for k, i in ids.items()})
        for arm in (0, 1):
            a, b = [list(ids.values()) for _, owner, _, ids, _, m in self.packs if m and owner == arm]
            self.assertEqual(a, b[::-1])
        self.assertEqual(self.packs[-2][1], 1 - self.packs[-1][1])
        self.assertEqual(self.packs[-2][3], self.packs[-1][3])
        with patch.object(blind, "surface", side_effect=[("short", "table"), ("longer", "table")]):
            first, second = list(blind.packets(self.roots, self.cases, "pair"))[-2:]
        self.assertNotEqual(first[4]["L"], first[4]["R"])
        self.assertEqual((first[4]["L"], first[4]["R"]), (second[4]["R"], second[4]["L"]))

    def test_flips_and_split_ties_are_not_wins(self):
        self.fill()
        report = blind.score(self.roots, self.out)
        self.assertEqual(report["pairs"], {"baseline": 1, "candidate": 0, "order_flip": 1, "split_tie": 1,
                                           "tie": len(self.cases) - 3})
        self.assertEqual(blind.verdict(1, 1), "candidate")
        self.assertEqual(report["candidate"]["changed"], [])
        # A missed activation must remain visible even if routing on other items is perfect.
        name, arm, _, ids, _, _ = self.packs[0]
        target = next(k for k, i in ids.items() if self.cases[i]["should_trigger"])
        for file in ("select.json", "route.json"):
            r = blind.read(self.out / name / file)["answers"]
            if file == "select.json":
                r[target] = False
            else:
                del r[target]
            self.answer(name, file, r)
        diff = blind.score(self.roots, self.out)[("baseline", "candidate")[arm]]
        self.assertEqual(diff["changed"], [self.cases[ids[target]]["id"]])

    def test_invalid_or_stale_evidence_is_rejected(self):
        self.fill()
        for path, bad in [
            ("p0/packet.json", b"{}"), ("p1/modes.md", b"changed"),
            ("q1/judge.json", (self.out / "q0/judge.json").read_bytes()),
            ("p0/select.json", b'{"ticket":"a","ticket":"b"}'), ("private.json", b"{}"),
        ]:
            with self.subTest(path=path):
                f = self.out / path
                saved = f.read_bytes()
                f.write_bytes(bad)
                with self.assertRaises(ValueError):
                    blind.score(self.roots, self.out)
                f.write_bytes(saved)
        self.answer("p0", "route.json", {})
        with self.assertRaises(ValueError):
            blind.score(self.roots, self.out)

    def test_missing_decisions_and_overwrite_rejected(self):
        with self.assertRaises(FileExistsError):
            blind.prepare(self.roots, self.out)
        with self.assertRaises(FileNotFoundError):
            blind.score(self.roots, self.out)
        self.fill()
        self.answer("q1", "judge.json", {k: "L" for k in self.packs[-1][3] if k != "2"})
        with self.assertRaises(ValueError):
            blind.score(self.roots, self.out)
