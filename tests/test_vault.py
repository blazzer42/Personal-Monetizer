"""Encryption of the public bundle: nothing readable is published, and only the code opens it."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src.processors.models import VisualAsset
from src.utils import vault
from tests.test_cli_actions import _idea, _store

ROOT = Path(__file__).resolve().parent.parent
CODE = "lampe orage violon sentier"
SECRET = "Readable draft that must never be public"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(vault, "HEADER_FILE", tmp_path / "vault_header.bin")
    monkeypatch.setattr(vault, "ITERATIONS", 1000)
    monkeypatch.delenv("STUDIO_CODE", raising=False)
    monkeypatch.delenv("STUDIO_CODE_PREVIOUS", raising=False)


def _site(tmp_path, name="_site"):
    from scripts.build_pages import build_pages_site

    drafts = tmp_path / "drafts"
    (drafts / "2026-12-24").mkdir(parents=True, exist_ok=True)
    (drafts / "2026-12-24" / "a.png").write_bytes(b"\x89PNG chart bytes")
    store = _store(tmp_path)
    if not store.get_idea("a"):
        idea = _idea("a")
        idea.draft.tweets = [SECRET]
        idea.draft.visual = VisualAsset(title="Chart", subtitle="", source_attribution="", png_path=str(drafts / "2026-12-24" / "a.png"))
        store.add_ideas([idea])
    return build_pages_site(output_dir=tmp_path / name, store_path=store.path,
                            history_path=tmp_path / "h.json", drafts_dir=drafts)


def _files(site):
    return {p.relative_to(site).as_posix(): p.read_bytes() for p in site.rglob("*") if p.is_file()}


def test_sealed_site_shows_nothing_and_opens_again(tmp_path):
    site = _site(tmp_path)
    (site / "added-later.json").write_text(SECRET)
    before = _files(site)
    vault.seal_site(site, CODE)
    after = _files(site)
    readable = {n for n in after if not n.startswith("f/")} - {"state.enc", "index.enc"}
    assert readable <= vault.PUBLIC_FILES
    assert not any(SECRET.encode() in data or b"PNG chart" in data for data in after.values())
    assert not (site / "media").exists()

    vault.open_site(site, [CODE])
    opened = _files(site)
    for name, data in before.items():
        if name != "state.json":
            assert opened[name] == data, name
    idea = json.loads(opened["state.json"])["accounts_state"]["market_signal_lab"]["ideas"][0]
    assert idea["draft"]["tweets"] == [SECRET]
    assert idea["media_url"].startswith("./f/")


def test_unchanged_files_keep_the_same_bytes(tmp_path):
    one, two = _site(tmp_path, "one"), _site(tmp_path, "two")
    header = vault.new_header()
    vault.seal_site(one, CODE, header)
    vault.seal_site(two, CODE, header)
    assert {n: d for n, d in _files(one).items() if n.startswith("f/")} == {
        n: d for n, d in _files(two).items() if n.startswith("f/")}


def test_never_falls_back_to_a_readable_site(tmp_path, monkeypatch):
    from scripts.vault import open_command, seal_command

    monkeypatch.setenv("STUDIO_CODE", CODE)
    site = _site(tmp_path)
    open_command(site)
    seal_command(site)
    monkeypatch.setenv("STUDIO_CODE", "une tout autre phrase")
    with pytest.raises(vault.VaultError, match="does not open"):
        open_command(site)
    monkeypatch.setenv("STUDIO_CODE", CODE)
    open_command(site)
    monkeypatch.delenv("STUDIO_CODE")
    with pytest.raises(vault.VaultError, match="missing"):
        open_command(tmp_path / "_site")
    vault.HEADER_FILE.write_bytes(vault.new_header())
    with pytest.raises(vault.VaultError, match="nothing is published"):
        seal_command(_site(tmp_path, "next"))


def test_changing_the_code(tmp_path, monkeypatch):
    from scripts.vault import open_command, seal_command

    old_site = _site(tmp_path, "old")
    vault.seal_site(old_site, CODE)
    new_code = "cerise nuage tambour falaise"
    monkeypatch.setenv("STUDIO_CODE", new_code)
    monkeypatch.setenv("STUDIO_CODE_PREVIOUS", CODE)
    open_command(old_site)
    site = _site(tmp_path, "new")
    seal_command(site)
    with pytest.raises(vault.VaultError):
        vault.open_site(site, [CODE])
    vault.open_site(site, [new_code])


@pytest.mark.parametrize("code", ["1234", "123456789012", "aaaaaaaaaaaaaaaa", "motdepasse"])
def test_weak_codes_are_refused(code):
    with pytest.raises(vault.VaultError, match="too weak"):
        vault.check_strength(code)


@pytest.mark.skipif(not shutil.which("node"), reason="Node is not installed")
def test_phone_and_pipeline_speak_the_same_format(tmp_path, monkeypatch):
    site = _site(tmp_path)
    vault.seal_site(site, CODE)
    script = """
      const fs = require('fs'), V = require(process.argv[1]), site = process.argv[2];
      (async () => {
        const raw = fs.readFileSync(site + '/state.enc');
        const buffer = raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.length);
        const header = V.readHeader(buffer);
        const wrong = await V.openState(await V.derive('pas le bon code', header), buffer).then(() => 'opened', () => 'refused');
        const key = await V.derive(' lampe orage violon sentier ', header);
        const idea = (await V.openState(key, buffer)).accounts_state.market_signal_lab.ideas[0];
        const label = idea.media_url.slice(2);
        const png = Buffer.from(await V.decrypt(key, new Uint8Array(fs.readFileSync(site + '/' + label)), label));
        console.log(JSON.stringify({ wrong, tweet: idea.draft.tweets[0], png: png.toString('latin1'),
          payload: 'enc:' + await V.encrypt(key, '{"text":"été €"}', 'payload') }));
      })();
    """
    run = subprocess.run(["node", "-e", script, str(ROOT / "src/web/phone/vault.js"), str(site)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    assert (out["wrong"], out["tweet"]) == ("refused", SECRET)
    assert out["png"].endswith("PNG chart bytes")

    monkeypatch.setenv("STUDIO_CODE", CODE)
    vault.HEADER_FILE.write_bytes((site / "state.enc").read_bytes()[: vault.HEADER.size])
    assert json.loads(vault.open_payload(out["payload"])) == {"text": "été €"}
    monkeypatch.setenv("STUDIO_CODE", "une tout autre phrase")
    with pytest.raises(vault.VaultError):
        vault.open_payload(out["payload"])


def test_plain_payload_still_works():
    assert vault.open_payload('{"ops": []}') == '{"ops": []}'
