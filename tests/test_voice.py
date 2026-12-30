""""Clutch, clip that": it hears the words and nothing else, and the microphone is closed whenever you don't play."""
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clipper import settings, voice as V  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
NET = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319")
pytestmark = pytest.mark.skipif(not (NET / "csc.exe").exists(), reason="needs the C# compiler that comes with Windows")

# stands in for the real program: writes down what it's told, and answers what its name says
FAKE = """using System; using System.IO; class F { static void Main() {
  string me = System.Reflection.Assembly.GetExecutingAssembly().Location, a = Path.GetFileNameWithoutExtension(me);
  Console.WriteLine("ready");
  for (string l; (l = Console.ReadLine()) != null;) { File.AppendAllText(me + ".txt", l + "\\n");
    if (l == "on") { if (a == "dies") return; Console.WriteLine(a); } } } }"""


def wait(cond, secs=8.0):
    end = time.monotonic() + secs
    while not cond() and time.monotonic() < end:
        time.sleep(.02)
    return cond()


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(V, "LOOK", .02)
    (tmp_path / "f.cs").write_text(FAKE)
    made = []

    def make(answer: str, exists=True):
        exe = tmp_path / f"{answer}.exe"
        if exists:
            subprocess.run([str(NET / "csc.exe"), "/nologo", f"/out:{exe}", str(tmp_path / "f.cs")], check=True,
                           capture_output=True)
        v = V.Voice(lambda: v.allowed, lambda: v.clips.append(1), lambda m: v.said.append(m), exe)
        v.allowed, v.clips, v.said, v.told_it = False, [], [], lambda: (
            (tmp_path / f"{answer}.exe.txt").read_text().split() if (tmp_path / f"{answer}.exe.txt").exists() else [])
        made.append(v)
        v.start()
        return v
    yield make
    for v in made:
        v.stop()


def test_it_listens_only_when_it_may(fake):
    v = fake("clip")
    time.sleep(.2)
    assert v._p is None                                                     # nothing runs before it's needed
    v.allowed = True
    assert wait(lambda: v.clips == [1]) and v.told_it() == ["on"]
    v.allowed = False
    assert wait(lambda: v.told_it() == ["on", "off"])
    p = v._p
    v.stop()
    assert p.poll() is not None and v.clips == [1] and not v.said           # an update can replace its file


@pytest.mark.parametrize("answer", ["no-microphone", "no-language", "dies", "missing"])
def test_what_is_wrong_is_said_once(fake, answer):
    v = fake(answer, exists=answer != "missing")
    v.allowed = True
    assert wait(lambda: v.said) and wait(lambda: v._p is None)
    assert v.said == [V.TROUBLE["error" if answer == "dies" else answer]]
    for _ in range(3):                                                      # it tries again next time, quietly
        v.allowed = False
        time.sleep(.1)
        v.allowed = True
        time.sleep(.2)
    assert len(v.said) == 1 and not v.clips
    v.retry()                                                               # you switched it off and on
    assert wait(lambda: len(v.said) == 2) or answer == "dies"


def test_it_is_off_until_you_turn_it_on():
    assert settings.DEFAULTS["general"]["voice_clip"] is False


def test_when_the_window_lets_it_listen(monkeypatch):
    from types import SimpleNamespace
    from clipper import gui
    from clipper.gui import MainWindow
    opened, asked = [True], []
    monkeypatch.setattr(gui, "process_running", lambda n: asked.append(n) or opened[0])
    w = SimpleNamespace(s={"general": {"voice_clip": True, "process_names": ["Overwatch.exe"]}}, _ending=False,
                        runner=SimpleNamespace(paused=False, _playing=lambda: False))
    may = lambda: MainWindow._may_listen(w)  # noqa: E731
    assert may() and asked == ["Overwatch.exe"]                             # you're in another program: it still listens
    opened[0] = False
    assert not may()                                                        # the game is closed
    opened[0], w.runner.paused = True, True
    assert not may()
    w.runner.paused, w.s["general"]["voice_clip"] = False, False
    assert not may()


SAY = """Add-Type -AssemblyName System.Speech
$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, 'Sixteen', 'Mono'); $n = 0
foreach ($p in $args[1].Split('|')) { $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
  $s.SetOutputToWaveFile("$($args[0])\\$n.wav", $f); $b = New-Object System.Speech.Synthesis.PromptBuilder
  $b.AppendBreak([TimeSpan]::FromSeconds(.6)); $b.AppendText($p); $b.AppendBreak([TimeSpan]::FromSeconds(1)); $s.Speak($b); $s.Dispose(); $n++ }"""


@pytest.fixture(scope="module")
def heard(tmp_path_factory):
    d = tmp_path_factory.mktemp("voice")
    exe, words = d / "CLUTCH-voice.exe", ["clutch clip that", "metal clip that", "clutch, clip that", "hey clutch clip that",
                                          "hey metal clip that", "hey clutch, clip that", "clip that", "that was so clutch",
                                          "he clipped that", "hey clip that", "hey clutch",
                                          "can you clip that", "clutch heal thanks", "push the point now", "gold medal"]
    ps = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
    subprocess.run([*ps, str(ROOT / "tools/voice/make.ps1"), "-Out", str(exe)], check=True, capture_output=True)
    if subprocess.run([str(exe)], input="", capture_output=True, text=True).stdout.split() != ["ready"]:
        pytest.skip("Windows has no English speech recognition here")
    (d / "say.ps1").write_text(SAY)
    subprocess.run([*ps, str(d / "say.ps1"), str(d), "|".join(words)], check=True, capture_output=True)
    if not (d / "0.wav").exists():
        pytest.skip("Windows has no voice to say it with here")
    return {w: subprocess.run([str(exe), "--file", str(d / f"{i}.wav")], capture_output=True, text=True, timeout=30).stdout
            for i, w in enumerate(words)}


def test_the_words_make_a_clip_and_other_talk_does_not(heard):
    assert [w for w, out in heard.items() if "CLIP" in out] == ["clutch clip that", "metal clip that", "clutch, clip that",
                                                                "hey clutch clip that", "hey metal clip that", "hey clutch, clip that"]


def test_it_never_writes_down_what_you_say(heard):
    assert not any(word in out.split() for w, out in heard.items() for word in w.replace(",", "").split() if word != "clip")
    code = (ROOT / "tools/voice/Voice.cs").read_text(encoding="utf-8")
    assert not any(x in code for x in ("DictationGrammar", "System.Net", "File.Write", "File.Append", "WriteToWave"))
