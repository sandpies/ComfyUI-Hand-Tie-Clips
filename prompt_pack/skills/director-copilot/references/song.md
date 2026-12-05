# Song: writing it (if needed) and measuring it

## What the user may have

| They have | Do |
|---|---|
| Song file + lyrics | Measure the file; align their lyrics to the timed lines. Best case. |
| Song file only | Measure with `--listen`; machine lyrics are rough (names, slang, ad-libs come out wrong). Ask them to correct the section table. |
| Lyrics only (song not made yet) | Plan the story per section now. Wait for the audio before fitting any timing. |
| Neither | Brainstorm with them, then write lyrics with section tags (below) for whatever music generator or musician they use. |

Do not assume a particular music service. Ask what they make songs with only if it changes the
format they need.

## Writing a song for a video

A song that is easy to film:
- **1:30-2:00.** Long enough for a story, short enough to render.
- **Short intro** (under ~10 s). Intro time is screen time with nobody singing.
- **Clear sections**, each tagged: `[Intro]`, `[Verse 1: Name]`, `[Pre-Hook: Name]`, `[Hook: all]`,
  `[Bridge]`, `[Drop]`, `[Outro: Name]`, `[End]`. Put the singer in the tag for multi-singer songs.
- **Name the characters in the lyrics** when they are the cast; it ties the words to the faces.
- **Verses that describe actions** ("grab chips, grab juice", "cut the wire") give the video its
  beats for free.
- **A breakdown or drop with no vocals** is a natural place for a spectacle shot nobody sings in.
- Style line: genre, BPM, instrumentation, the voices (e.g. "two male rappers, deep baritone and
  gritty mid-range"), "short intro". Generators often use one voice for everything; tell the user
  how to regenerate a section if two singers sound the same.

## Measuring

```
<comfy-python> scripts/song_map.py <song> --listen --out songmap.json
<comfy-python> scripts/song_map.py <song> --relisten 40-66 66-84     # spans the lyrics missed
<comfy-python> scripts/song_map.py <song> --lyrics LYRICS.md --out songmap.json   # lyrics KNOWN
```

**When the lyrics are known, use `--lyrics`, not `--listen`.** It times the given words by forced
alignment (torchaudio MMS_FA, on the Demucs vocal stem, CPU) instead of guessing them: on Tomare it
put verse 1, the pre-hook, both hook とまれ shouts, the bridge and the hard stop within ~0.3 s of
the hand-checked times, where Whisper had heard almost none of verse 1. Give it the lyrics as
actually sung (a generator repeats or drops lines; fix the file first). Japanese kana is romanised
built in; write a reading after any kanji, `右(みぎ)へ`, or it is skipped. Stacked or gang vocals
score low but keep their order; under 0.12 is flagged for the ear. Chant hooks (gang vocals, a two-word
chant) no longer sink the whole map: a repeated section is placed where its sound repeats the first
one, a clean drop never holds a line, and the note says which sections were placed that way
(measured 12-03: Yoko's hook 2, bridge and final hook went from up to 17 s off to on the bar). Lines with no `[Section]` tag of
their own are counted in the section above them.

Read the output for:
- **Tempo and bar.** Most songs are 4/4. If it reports 3 or 6 beats per bar, or a tempo that
  does not fit the song's feel, it is probably a misread (a 147 BPM song once read as 110). Ask the
  user, or count bars against the lyric line spacing.
- **Phase drift warning.** Downbeats are then tracked per 20 s; use `downbeats` from the JSON
  (the fitter does).
- **Sung bars** (`*`) and **timed lyric lines**. Whisper often drops dense or quiet stretches. A gap
  of 10+ s inside a sung section is a missed passage, not silence: re-listen that span, then ask.
- **Where the music really ends** (`sound ends`). The film ends just after the last sound.

## The section table

Before any story work, show the user this, and ask them to confirm by ear:

| Song | Section | Who sings | Lyrics (first words) |
|---|---|---|---|
| 0:00-0:11 | Intro | nobody / spoken | ... |
| 0:11-0:28 | Verse 1 | A | "Red jacket..." |

- Section starts land on downbeats; write them to 2 decimals from the downbeat list.
- Mark every instrumental stretch. Those hops get no singing.
- Say plainly which rows you guessed.

The cut times you pass to `fit_cuts.py` come from this table: one per hop boundary.
