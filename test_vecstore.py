"""Incremental, content-addressed vector indexes (C03, tools/vecstore.py, VECTORS.md).

Default tests need no model, GPU or torch: a word-level tokenizer and a deterministic
fake embedder stand in. Opt in to the real release with LEXSCOPE_RELEASE and
LEXSCOPE_MODEL (read-only checks of the keyed active index).
"""

import copy
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import numpy as np
    from tokenizers import Tokenizer, models, pre_tokenizers
except ImportError:  # Basic install
    np = None

from tools import vecstore as vs
from tools import verify_model as vm

ROOT = Path(__file__).resolve().parent
MODEL = Path(os.environ["LEXSCOPE_MODEL"]) if os.environ.get("LEXSCOPE_MODEL") else None
RELEASE = (
    Path(os.environ["LEXSCOPE_RELEASE"]) if os.environ.get("LEXSCOPE_RELEASE") else None
)
DIM = 8
WORDS = [f"w{i}" for i in range(3000)]
EXTRA = [
    *("passage:", "query:", "Art.", "§", "1", "2", "3", "4", "5"),
    *("Ustawa", "Kodeks", "o", "sporcie", "pracy", "nowy"),
]


def write_tokenizer(path):
    vocab = {"<s>": 0, "<pad>": 1, "</s>": 2, "[UNK]": 3}
    for w in EXTRA + WORDS:
        vocab.setdefault(w, len(vocab))
    tok = Tokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
    tok.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
    tok.save(str(path))
    return path


def fake_manifest(name="test/fake-a", revision="a" * 40, **embedding):
    return {
        "model": name,
        "revision": revision,
        "embedding": {
            "dim": DIM,
            "pooling": "cls",
            "normalize": True,
            "query_prefix": "query: ",
            "passage_prefix": "passage: ",
            "vectors_format": "cls-v1-416-32",
            "special_ids": {"cls": 0, "pad": 1, "sep": 2},
            **embedding,
        },
        "files": {
            "model.safetensors": {"sha256": hashlib.sha256(name.encode()).hexdigest()},
            "tokenizer.json": {"sha256": "2" * 64},
        },
    }


class FakeEmbedder:
    """Deterministic vector per token sequence; counts sequences and calls."""

    def __init__(self, salt=b"", fail_at=None):
        self.salt, self.fail_at = salt, fail_at
        self.calls, self.seqs = 0, []

    def __call__(self, seqs):
        if self.fail_at is not None and self.calls == self.fail_at:
            raise RuntimeError("embedder failed")
        self.calls += 1
        self.seqs.extend(tuple(s) for s in seqs)
        out = []
        for s in seqs:
            seed = hashlib.sha256(self.salt + np.asarray(s, "<u4").tobytes()).digest()
            v = np.random.default_rng(int.from_bytes(seed[:8], "little")).normal(
                size=DIM
            )
            out.append(v / np.linalg.norm(v))
        return np.array(out, dtype=np.float32)


def text(start, n):
    return " ".join(WORDS[(start + i) % len(WORDS)] for i in range(n))


UNITS = [
    ("DU/1/1", "Art. 1", text(0, 50)),
    ("DU/1/1", "Art. 2", text(100, 1200)),  # four windows: 0, 384, 768, 1152
    ("DU/1/1", "Art. 3", text(50, 20)),
    ("DU/1/1", "Art. 3", text(50, 20)),  # duplicate label and text: one key
    ("DU/2/2", "§ 1", text(1500, 500)),
    ("DU/2/2", "§ 2", ""),
]
TITLES = {"DU/1/1": "Ustawa o sporcie", "DU/2/2": "Kodeks pracy"}


def make_release(root, units=UNITS, titles=TITLES):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    for name in ("units.sqlite", "acts.sqlite"):
        (root / name).unlink(missing_ok=True)
    with sqlite3.connect(root / "units.sqlite") as db:
        db.execute("CREATE TABLE units(id TEXT, eli TEXT, label TEXT, body TEXT)")
        db.executemany(
            "INSERT INTO units(id,eli,label,body) VALUES (?,?,?,?)",
            [(f"f{i}", *u) for i, u in enumerate(units)],
        )
    with sqlite3.connect(root / "acts.sqlite") as db:
        db.execute("CREATE TABLE acts(eli TEXT, title TEXT)")
        db.executemany("INSERT INTO acts VALUES (?,?)", titles.items())
    return root


def quiet(*_, **__):
    return None


def arrays(root, manifest):
    """(rows, offsets, keys, vectors) of the committed index, concatenated."""
    index = vs.open_index(root, manifest)
    parts = []
    for file, *_ in index.blocks:
        with np.load(file) as z:
            parts.append((z["row"], z["offset"], z["v"]))
    return (
        np.concatenate([p[0] for p in parts]),
        np.concatenate([p[1] for p in parts]),
        np.load(index.keys),
        np.concatenate([p[2] for p in parts]),
    )


def tree(folder):
    """Bytes of every file under folder (to prove a source index is not touched)."""
    return {
        str(p.relative_to(folder)): p.read_bytes()
        for p in sorted(Path(folder).rglob("*"))
        if p.is_file() and p.name != ".lock"
    }


@unittest.skipIf(np is None, "needs the semantic extra (numpy, tokenizers)")
class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tok = write_tokenizer(self.tmp / "tokenizer.json")
        self.manifest = fake_manifest()

    def build(self, root, embed=None, **kw):
        embed = embed or FakeEmbedder()
        stats = vs.build(root, self.manifest, self.tok, embed, log=quiet, **kw)
        return stats, embed

    def keys_of(self, title, label, body, manifest=None):
        space = vs.Space(manifest or self.manifest)
        chunker = vs.Chunker(self.tok, space)
        return [space.key(q) for _, _, q in chunker.chunks([(1, title, label, body)])]


class KeyTests(Base):
    def test_key_changes_with_every_input(self):
        base = self.keys_of("Ustawa o sporcie", "Art. 1", text(0, 30))
        vs.FORMATS["cls-v1-416-32-copy"] = vs.FORMATS["cls-v1-416-32"]
        self.addCleanup(vs.FORMATS.pop, "cls-v1-416-32-copy")
        changed = {
            "model": fake_manifest("test/fake-b"),
            "revision": fake_manifest(revision="b" * 40),
            "format": fake_manifest(vectors_format="cls-v1-416-32-copy"),
            "prefix": fake_manifest(passage_prefix="query: "),
        }
        weights = copy.deepcopy(self.manifest)
        weights["files"]["model.safetensors"]["sha256"] = "9" * 64
        changed["weights"] = weights
        for name, manifest in changed.items():
            with self.subTest(name):
                other = self.keys_of(
                    "Ustawa o sporcie", "Art. 1", text(0, 30), manifest
                )
                self.assertNotEqual(base, other)
        for name, args in {
            "title": ("Kodeks pracy", "Art. 1", text(0, 30)),
            "label": ("Ustawa o sporcie", "Art. 2", text(0, 30)),
            "text": ("Ustawa o sporcie", "Art. 1", text(0, 29) + " nowy"),
        }.items():
            with self.subTest(name):
                self.assertNotEqual(base, self.keys_of(*args))

    def test_key_ignores_rowid_order_files_and_whitespace(self):
        a = make_release(self.tmp / "a")
        b = make_release(
            self.tmp / "b",
            [("DU/9/9", "Art. 7", text(7, 7)), *reversed(UNITS)],
            {**TITLES, "DU/9/9": "Kodeks pracy"},
        )
        self.assertNotEqual(
            vs.digest(a / "units.sqlite"), vs.digest(b / "units.sqlite")
        )
        space = vs.Space(self.manifest)
        chunker = vs.Chunker(self.tok, space)
        keys = [
            {k.tobytes() for blk in vs.release_blocks(r, chunker) for k in blk[3]}
            for r in (a, b)
        ]
        self.assertLess(keys[0], keys[1])
        spaced = self.keys_of("Ustawa o sporcie", "Art. 1", "  w0\n\fw1   w2 ")
        self.assertEqual(spaced, self.keys_of("Ustawa o sporcie", "Art. 1", "w0 w1 w2"))

    def test_title_counts_only_as_embedded(self):
        long_title = text(0, 100)
        cut = (
            long_title.rsplit(" ", 1)[0] + " nowy"
        )  # word 100 is past the 88-token cut
        self.assertEqual(
            self.keys_of(long_title, "Art. 1", "w5"), self.keys_of(cut, "Art. 1", "w5")
        )

    def test_long_unit_windows(self):
        space = vs.Space(self.manifest)
        chunks = list(
            vs.Chunker(self.tok, space).chunks(
                [(1, "Kodeks pracy", "Art. 1", text(0, 1200))]
            )
        )
        self.assertEqual([s for _, s, _ in chunks], [0, 384, 768, 1152])
        self.assertTrue(
            all(len(q) == 1 + 5 + min(416, 1200 - s) + 1 for _, s, q in chunks)
        )


class BuildTests(Base):
    def test_first_build_embeds_each_distinct_chunk_once(self):
        root = make_release(self.tmp / "r")
        stats, embed = self.build(root)
        self.assertEqual(stats["chunks"], 1 + 4 + 1 + 1 + 2 + 1)
        self.assertEqual(stats["unique_keys"], stats["chunks"] - 1)
        self.assertEqual(len(embed.seqs), stats["unique_keys"])
        rows, _, _, vectors = arrays(root, self.manifest)
        self.assertEqual(sorted(set(rows.tolist())), [1, 2, 3, 4, 5, 6])
        self.assertEqual(vectors.dtype, np.float16)
        self.assertEqual(vs.check_index(vs.open_index(root, self.manifest)), [])

    def test_rebuild_without_changes_embeds_and_writes_nothing(self):
        root = make_release(self.tmp / "r")
        self.build(root)
        before = tree(root / "vectors")
        stats, embed = self.build(root)
        self.assertEqual((embed.calls, stats["written"]), (0, False))
        self.assertEqual(tree(root / "vectors"), before)

    def test_changed_release_embeds_only_affected_chunks(self):
        old = make_release(self.tmp / "old")
        self.build(old)
        source = tree(old / "vectors")
        units = list(UNITS)
        units[0] = ("DU/1/1", "Art. 1", text(0, 49) + " nowy")  # edited: 1 chunk
        del units[2]  # removed (its twin stays): rowids shift
        units.insert(1, ("DU/1/1", "Art. 1a", text(900, 10)))  # added: 1 chunk
        new = make_release(self.tmp / "new", units)
        stats, embed = self.build(new, reuse=[old])
        self.assertEqual(len(embed.seqs), 2)
        self.assertEqual(stats["reused_from_index"], stats["chunks"] - 2)
        self.assertEqual(tree(old / "vectors"), source)
        _, _, okeys, ovec = arrays(old, self.manifest)
        _, _, nkeys, nvec = arrays(new, self.manifest)
        stored = {k.tobytes(): v.tobytes() for k, v in zip(okeys, ovec, strict=True)}
        reused = [k.tobytes() in stored for k in nkeys]
        self.assertEqual(reused.count(False), 2)
        for k, v in zip(nkeys, nvec, strict=True):
            if k.tobytes() in stored:
                self.assertEqual(stored[k.tobytes()], v.tobytes())
        fresh = make_release(self.tmp / "fresh", units)
        self.build(fresh)
        for a, b in zip(
            arrays(new, self.manifest), arrays(fresh, self.manifest), strict=True
        ):
            np.testing.assert_array_equal(a, b)

    def test_middle_window_of_long_unit(self):
        old = make_release(self.tmp / "old")
        self.build(old)
        words = text(100, 1200).split()
        words[500] = "nowy"  # only in the window starting at 384
        units = [*UNITS[:1], ("DU/1/1", "Art. 2", " ".join(words)), *UNITS[2:]]
        stats, embed = self.build(make_release(self.tmp / "new", units), reuse=[old])
        self.assertEqual(len(embed.seqs), 1)
        self.assertEqual(stats["missing_keys"], 1)

    def test_plan_only_reads(self):
        old = make_release(self.tmp / "old")
        self.build(old)
        new = make_release(self.tmp / "new", UNITS[:-1] + [("DU/2/2", "§ 2", "w1")])
        stats = vs.build(new, self.manifest, self.tok, None, [old], log=quiet)
        self.assertEqual(stats["missing_keys"], 1)
        self.assertFalse((new / "vectors").exists())


def child(root, tok, point, at):
    """Build in a subprocess that SIGKILLs itself at a fault point."""
    script = f"""
import os, signal, sys
sys.path.insert(0, {str(ROOT)!r})
from test_vecstore import FakeEmbedder, fake_manifest, quiet
from tools import vecstore as vs
def fault(point, i=None):
    if point == {point!r} and (i is None or i == {at!r}):
        os.kill(os.getpid(), signal.SIGKILL)
vs.build({str(root)!r}, fake_manifest(), {str(tok)!r}, FakeEmbedder(), batch=2,
         fault=fault, log=quiet)
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        timeout=120,
        check=False,
    )
    return proc.returncode


class CrashTests(Base):
    def reference(self, units):
        ref = make_release(self.tmp / "ref", units)
        self.build(ref, batch=2)
        return arrays(ref, self.manifest)

    def assert_same(self, root, ref):
        for a, b in zip(arrays(root, self.manifest), ref, strict=True):
            np.testing.assert_array_equal(a, b)

    def test_sigkill_at_every_stage_keeps_old_index_and_resumes(self):
        units = [*UNITS, ("DU/2/2", "§ 3", text(2000, 30)), ("DU/2/2", "§ 4", "w7")]
        ref = self.reference(units)
        # 11 distinct keys, 5 known from the old index: 6 new ones in 3 batches of 2
        for point, at in (
            ("batch", 1),
            ("journal-write", None),
            ("block", 0),
            ("blocks", None),
            ("manifest-tmp", None),
        ):
            with self.subTest(point):
                root = make_release(self.tmp / point, units[:2])
                self.build(root)
                old = vs.read_space(root / "vectors" / vs.Space(self.manifest).name)
                old_files = {f: Path(f).read_bytes() for f, *_ in old.blocks}
                make_release(root, units)
                self.assertEqual(child(root, self.tok, point, at), -signal.SIGKILL)
                # (a) the committed index is still the old one and intact
                still = vs.read_space(root / "vectors" / vs.Space(self.manifest).name)
                self.assertEqual(still.tag, old.tag)
                self.assertEqual(vs.check_index(still), [])
                self.assertEqual(
                    {f: Path(f).read_bytes() for f in old_files}, old_files
                )
                # (b) restart reuses every batch the journal holds
                plan = vs.build(root, self.manifest, self.tok, None, log=quiet)
                stats, embed = self.build(root, batch=2)
                self.assertEqual(
                    len(embed.seqs), stats["missing_keys"] - plan["missing_in_journal"]
                )
                self.assertEqual(stats["from_journal"], plan["missing_in_journal"])
                if point == "batch":
                    self.assertEqual(plan["missing_in_journal"], 4)  # batches 0 and 1
                if point == "journal-write":
                    self.assertGreater(plan["journal_discarded_bytes"], 0)
                    self.assertEqual(plan["missing_in_journal"], 0)
                if point in ("block", "blocks", "manifest-tmp"):
                    self.assertEqual(len(embed.seqs), 0)
                self.assert_same(root, ref)

    def test_exception_mid_embedding_then_resume(self):
        root = make_release(self.tmp / "r")
        with self.assertRaises(RuntimeError):
            self.build(root, FakeEmbedder(fail_at=2), batch=2)
        self.assertIsNone(
            vs.read_space(root / "vectors" / vs.Space(self.manifest).name)
        )
        stats, embed = self.build(root, batch=2)
        self.assertEqual(stats["from_journal"], 4)
        self.assertEqual(len(embed.seqs), stats["unique_keys"] - 4)
        self.assert_same(root, self.reference(UNITS))

    def test_corrupt_journal_record_is_cut_with_the_tail(self):
        root = make_release(self.tmp / "r")
        with self.assertRaises(RuntimeError):
            self.build(root, FakeEmbedder(fail_at=3), batch=2)
        journal = root / "vectors" / vs.Space(self.manifest).name / "journal.bin"
        data = bytearray(journal.read_bytes())
        record = vs.RECORD.size + 2 * (vs.KEY_BYTES + 2 * DIM)
        data[vs.JOURNAL_HEAD.size + record + 50] ^= 0xFF  # second of three records
        journal.write_bytes(bytes(data))
        stats, _ = self.build(root, batch=2)
        self.assertEqual(stats["journal_discarded_bytes"], 2 * record)
        self.assertEqual(stats["from_journal"], 2)
        self.assert_same(root, self.reference(UNITS))

    def test_manifest_is_written_last(self):
        root = make_release(self.tmp / "r")
        target = root / "vectors" / vs.Space(self.manifest).name
        seen = []

        def fault(point, i=None):
            seen.append((point, (target / "manifest.json").exists()))

        self.build(root, fault=fault)
        self.assertEqual(seen[-1], ("committed", True))
        self.assertTrue(all(not exists for _, exists in seen[:-1]))
        self.assertEqual(
            [p for p, _ in seen[-3:]], ["blocks", "manifest-tmp", "committed"]
        )

    def test_inconsistent_manifest_is_refused(self):
        root = make_release(self.tmp / "r")
        self.build(root)
        target = root / "vectors" / vs.Space(self.manifest).name
        tag = json.loads((target / "manifest.json").read_text())
        for change in ("chunks", "missing block", "resized keys"):
            with self.subTest(change):
                bad = copy.deepcopy(tag)
                if change == "chunks":
                    bad["chunks"] += 1
                elif change == "missing block":
                    bad["blocks"][0]["file"] = "g-x/000000000.npz"
                else:
                    bad["keys"]["bytes"] += 16
                (target / "manifest.json").write_text(json.dumps(bad))
                with self.assertRaisesRegex(ValueError, "Inconsistent vector index"):
                    vs.open_index(root, self.manifest)
        (target / "manifest.json").write_text("{")
        with self.assertRaisesRegex(ValueError, "Inconsistent"):
            vs.open_index(root, self.manifest)

    def test_second_build_waits_for_the_lock(self):
        root = make_release(self.tmp / "r")
        target = root / "vectors" / vs.Space(self.manifest).name
        target.mkdir(parents=True)
        with (
            vs.locked(target),
            self.assertRaisesRegex(ValueError, "Another vector build"),
        ):
            self.build(root)


class SpaceBase(Base):
    def setUp(self):
        super().setUp()
        self.other = fake_manifest("test/fake-b", "b" * 40)
        self.root = make_release(self.tmp / "r")

    def make_legacy(self, move=True):
        """The pre-C03 layout: vectors/manifest.json and vectors/NNN.npz."""
        space = vs.Space(self.manifest)
        target = self.root / "vectors" / space.name
        tag = json.loads((target / "manifest.json").read_text())
        for entry in tag["blocks"]:
            name = Path(entry["file"]).name
            shutil.copy(target / entry["file"], self.root / "vectors" / name)
        fields = "model revision format block dim units weights tokenizer titles"
        legacy = {k: tag[k] for k in fields.split()}
        (self.root / "vectors" / "manifest.json").write_text(json.dumps(legacy))
        if move:
            target.rename(self.tmp / "moved")
        return tag


class SpaceTests(SpaceBase):
    def test_two_models_side_by_side_never_share_vectors(self):
        self.build(self.root)
        vs.build(self.root, self.other, self.tok, FakeEmbedder(b"b"), log=quiet)
        a = vs.open_index(self.root, self.manifest)
        b = vs.open_index(self.root, self.other)
        self.assertNotEqual(a.dir, b.dir)
        self.assertEqual(a.tag["model"], "test/fake-a")
        self.assertEqual(b.tag["model"], "test/fake-b")
        ka = {k.tobytes() for k in np.load(a.keys)}
        kb = {k.tobytes() for k in np.load(b.keys)}
        self.assertFalse(ka & kb)
        self.assertEqual(
            vm.check_identity(a.tag, self.other)[0][:24], "vectors were built with "
        )

    def test_reuse_across_models_is_refused(self):
        self.build(self.root)
        new = make_release(self.tmp / "new")
        with self.assertRaisesRegex(ValueError, "never mixed"):
            vs.build(new, self.other, self.tok, FakeEmbedder(), [self.root], log=quiet)

    def test_journal_of_another_model_is_refused(self):
        with self.assertRaises(RuntimeError):
            self.build(self.root, FakeEmbedder(fail_at=1), batch=2)
        src = self.root / "vectors" / vs.Space(self.manifest).name / "journal.bin"
        dst = self.root / "vectors" / vs.Space(self.other).name
        dst.mkdir(parents=True)
        shutil.copy(src, dst / "journal.bin")
        with self.assertRaisesRegex(ValueError, "different model space"):
            vs.build(self.root, self.other, self.tok, FakeEmbedder(), log=quiet)

    def test_space_folder_with_other_identity_is_refused(self):
        self.build(self.root)
        weights = copy.deepcopy(self.manifest)  # same name and revision, other weights
        weights["files"]["model.safetensors"]["sha256"] = "9" * 64
        self.assertEqual(vs.Space(weights).name, vs.Space(self.manifest).name)
        with self.assertRaisesRegex(ValueError, "different model space"):
            vs.open_index(self.root, weights)

    def test_legacy_index_of_another_model_is_refused_at_search_time(self):
        self.build(self.root)
        self.make_legacy()
        index = vs.open_index(self.root, self.other)
        self.assertEqual(index.layout, "legacy")
        self.assertTrue(vm.check_identity(index.tag, self.other))


class AdoptTests(SpaceBase):
    def test_adopt_derives_keys_without_embedding(self):
        self.build(self.root)
        built = self.make_legacy()
        tag = vs.adopt(self.root, self.manifest, self.tok, log=quiet)
        self.assertEqual(tag["generation"], built["generation"])
        self.assertTrue(all(e["file"].startswith("../") for e in tag["blocks"]))
        index = vs.open_index(self.root, self.manifest)
        self.assertEqual(index.layout, vs.LAYOUT)
        self.assertEqual(
            np.load(index.keys).tobytes(),
            np.load(self.tmp / "moved" / built["keys"]["file"]).tobytes(),
        )
        stats, embed = self.build(self.root)
        self.assertEqual((len(embed.seqs), stats["written"]), (0, False))
        new = make_release(self.tmp / "new", UNITS[:-1])
        stats, embed = self.build(new, reuse=[self.root])
        self.assertEqual(len(embed.seqs), 0)

    def test_adopt_refuses_different_chunking(self):
        self.build(self.root)
        self.make_legacy()
        file = self.root / "vectors" / "000000000.npz"
        with np.load(file) as z:
            parts = dict(z)
        parts["offset"] = parts["offset"] + 1
        vs.write_npz(file, parts)
        with self.assertRaisesRegex(ValueError, "Chunking differs"):
            vs.adopt(self.root, self.manifest, self.tok, log=quiet)
        self.assertFalse(
            (
                self.root / "vectors" / vs.Space(self.manifest).name / "manifest.json"
            ).exists()
        )

    def test_adopt_refuses_another_model(self):
        self.build(self.root)
        self.make_legacy()
        with self.assertRaisesRegex(ValueError, "another model space"):
            vs.adopt(self.root, self.other, self.tok, log=quiet)


@unittest.skipUnless(
    MODEL and RELEASE and np is not None, "set LEXSCOPE_MODEL and LEXSCOPE_RELEASE"
)
class RealReleaseTests(unittest.TestCase):
    def test_active_index_keys_cover_all_chunks(self):
        manifest = vm.manifest_for(MODEL)
        index = vs.open_index(RELEASE, manifest)
        self.assertEqual(index.layout, vs.LAYOUT, "run python -m tools.vecstore adopt")
        legacy = json.loads((RELEASE / "vectors/manifest.json").read_text())
        self.assertEqual(vm.check_identity(index.tag, manifest), [])
        self.assertEqual(
            (index.tag["units"], index.tag["titles"]),
            (legacy["units"], legacy["titles"]),
        )
        self.assertEqual(
            np.load(index.keys, mmap_mode="r").shape,
            (index.tag["chunks"], vs.KEY_BYTES),
        )
        total = 0
        for file, first, n in index.blocks:
            self.assertEqual(file.parent, (RELEASE / "vectors").resolve())
            with np.load(file) as z:
                self.assertEqual(len(z["row"]), n)
            total += n
        self.assertEqual(total, index.tag["chunks"])
        self.assertEqual(vs.check_index(index), [])


if __name__ == "__main__":
    unittest.main()
