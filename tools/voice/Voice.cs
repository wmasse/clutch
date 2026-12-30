// CLUTCH-voice.exe: tells CLUTCH when you say "Clutch, clip that". Windows' own speech recognizer does the listening,
// on this PC and without the internet.
//
// It keeps nothing. It knows a few phrases and can't write down anything else, no sound or words are saved or sent, and
// the only thing it ever tells CLUTCH is "clip". The microphone is only open between "on" and "off".
//
// CLUTCH writes on / off lines to it; it ends when that pipe closes, so it can't be left behind.
// Answers: ready, listening, resting, clip, no-language, no-microphone, error <kind>.
//   --file FILE.wav   listens to a file instead and prints each phrase with its score, to test it
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Speech.Recognition;
using System.Threading;

static class Voice
{
    // "Medal" and "metal" sound the same to it, and people say either
    static readonly string[] Bare = { "clutch", "metal", "medal" };
    // "Hey Clutch" too: without it here, that is often heard as something else
    static readonly string[] Names = Bare.Concat(Bare.Select(n => "hey " + n)).ToArray();
    // What people say that comes close. Hearing one of these is not a clip.
    static readonly string[] Others = {
        "clutch", "metal", "medal", "hey clutch", "hey metal", "hey medal", "hey", "hey clip that", "clip", "clip that", "clip it", "that clip", "nice clip", "clutch that", "that was clutch",
        "so clutch", "what a clutch", "clutch it", "clutch up", "come on clutch", "clutch play", "clutch heal that", "clutch hit that",
        "clutch kill that", "clutch get that", "clutch did that", "clutch like that", "he clipped that", "i can't clip that",
        "did you clip that", "can you clip that", "someone clip that", "please clip that", "watch that", "catch that", "touch that",
        "much clip that", "such a clip", "metal ranks", "heavy metal", "gold medal", "get that", "kill that", "hit that",
        "help that", "drop that", "flip that", "clutch flip that", "what a clutch flip", "what a clutch flip that was", "skip that", "click that", "look at that" };
    const double Sure = 0.75;        // the whole phrase at once: lower lets ordinary talk through
    const double SureOfPart = 0.80;  // "Clutch ..." and "clip that" said apart
    const double Pause = 1.2;        // seconds, at most, between those two
    static double named = double.NegativeInfinity;  // when the last name ended
    static readonly object Gate = new object();
    static DateTime last = DateTime.MinValue;

    static void Say(string s) { lock (Gate) { Console.Out.WriteLine(s); Console.Out.Flush(); } }

    /// <summary>Was that the command, in one go or as a name and then "clip that"?</summary>
    static bool Asked(RecognitionResult r)
    {
        double from = r.Audio.AudioPosition.TotalSeconds, to = from + r.Audio.Duration.TotalSeconds, since = from - named;
        named = double.NegativeInfinity;
        if (r.Grammar.Name == "clip") return r.Confidence >= Sure;
        if (r.Confidence < SureOfPart) return false;
        if (Names.Contains(r.Text)) named = to;
        return r.Text == "clip that" && since <= Pause;
    }

    static Grammar Phrases(string name, IEnumerable<string> words, CultureInfo c)
    {
        var b = new GrammarBuilder(new Choices(words.ToArray())) { Culture = c };
        return new Grammar(b) { Name = name };
    }

    static SpeechRecognitionEngine Make()
    {
        var known = SpeechRecognitionEngine.InstalledRecognizers().Where(r => r.Culture.TwoLetterISOLanguageName == "en").ToList();
        if (known.Count == 0) return null;
        var mine = known.FirstOrDefault(r => r.Culture.Equals(CultureInfo.CurrentCulture)) ?? known[0];
        var e = new SpeechRecognitionEngine(mine);
        // it would otherwise learn your voice and keep that in your Windows speech profile
        foreach (var s in new[] { "AdaptationOn", "PersistedBackgroundAdaptation" })
            try { e.UpdateRecognizerSetting(s, 0); } catch (KeyNotFoundException) { }
        e.LoadGrammar(Phrases("clip", Names.Select(n => n + " clip that"), mine.Culture));
        e.LoadGrammar(Phrases("other", Others, mine.Culture));
        e.EndSilenceTimeout = TimeSpan.FromSeconds(.25);
        e.EndSilenceTimeoutAmbiguous = TimeSpan.FromSeconds(.4);
        return e;
    }

    static int Main(string[] args)
    {
        try
        {
            using (var e = Make())
            {
                if (e == null) { Say("no-language"); return 3; }
                return args.Length == 2 && args[0] == "--file" ? File(e, args[1]) : Live(e);
            }
        }
        catch (Exception x) { Say("error " + x.GetType().Name); return 1; }
    }

    static int File(SpeechRecognitionEngine e, string wav)
    {
        var over = new ManualResetEvent(false);
        e.SpeechRecognized += (_, r) => Say(string.Format(CultureInfo.InvariantCulture, "{0} {1:0.00} at {2:0.0}",
            Asked(r.Result) ? "CLIP" : r.Result.Grammar.Name, r.Result.Confidence, r.Result.Audio.AudioPosition.TotalSeconds));
        e.RecognizeCompleted += (_, r) => over.Set();
        e.SetInputToWaveFile(wav);
        e.RecognizeAsync(RecognizeMode.Multiple);
        over.WaitOne();
        return 0;
    }

    static int Live(SpeechRecognitionEngine e)
    {
        bool on = false;
        e.RecognizeCompleted += (_, r) => { if (on && !r.Cancelled) { on = false; Say("no-microphone"); } };  // unplugged
        e.SpeechRecognized += (_, r) =>
        {
            if (!Asked(r.Result) || DateTime.UtcNow - last < TimeSpan.FromSeconds(2)) return;
            last = DateTime.UtcNow;
            Say("clip");
        };
        Say("ready");
        for (string line; (line = Console.In.ReadLine()) != null;)
        {
            if (line == "on" && !on)
            {
                try { e.SetInputToDefaultAudioDevice(); e.RecognizeAsync(RecognizeMode.Multiple); on = true; Say("listening"); }
                catch (InvalidOperationException) { Say("no-microphone"); }
            }
            else if (line == "off" && on)
            {
                on = false;
                e.RecognizeAsyncCancel();
                for (int i = 0; i < 100 && e.AudioState != AudioState.Stopped; i++) Thread.Sleep(10);
                e.SetInputToNull();  // lets go of the microphone
                named = double.NegativeInfinity;
                Say("resting");
            }
        }
        return 0;
    }
}
