# Automatic music theory

Every AI generation (AI Rhythm, New Melody, New Composition) runs a theory pass on its own.
There are no knobs for it, and nothing changes on the device panel. Code: `core/genesis_core/theory.py`.

## Rhythm: syncopation and accents

- **Syncopation** is measured as WNBD (weighted note-to-beat distance, Gómez et al. 2005) of the
  main rhythm. Each rotation of the pattern is ranked from least to most syncopated, so the
  scorer can tell, for example, the plain 5-in-16 from its bossa-nova rotation. Each genre has
  a target rank, derived from its existing syncopation range (Psytrance low, Breakbeat high).
- **Beat 1**: a main rhythm that hits the first beat of each bar scores higher.
- **Accents** are judged by metric theory. An accented note should sit on a beat, or be a real
  anticipation: an off-beat accent whose next beat is left empty.
- For each idea the AI makes, the generator also tries the rotation that best fits the genre.
  Any rotation close to the target counts, and the one nearest the AI's own choice wins, so
  ideas keep different grooves.

## Melody revision

For each idea, a revised melody is also tried:

1. Notes on beats move to the nearest chord tone of that bar's harmony (the pad/bass harmonic
   anchor, or the tonic chord).
2. After a leap larger than a fifth, the next note steps back (gap fill).
3. The phrase ends on the tonic or the fifth.

Only notes under melody onsets change, always to in-key, unmasked notes inside the melody's
range. The rhythm does not change.

## Pad turnaround (every 2 bars, automatic)

On beat 4 of every second bar (tick `t mod 7680 == 6720`), the pad always gets a gate,
OR-ed over whatever the template and the activity thinning produced. It still obeys the
pad's rest masks, the step mask, a missing master pulse and pad activity 0.

On that gate the pad plays the neighbouring diatonic chord of the last regular pad chord
(home degree h), then the next downbeat goes back to the pattern:

| Mode | Target degree | Notes that move | Example in C minor |
|---|---|---|---|
| Gentle | h + 5 | 1 | Cm -> Ab |
| Strong | h + 4 | 2 | Cm -> Gm |

The voicing is the pad's usual closest inversion. The genre picks the mode (pad
`preferRootFifth`, default 1.0 = strong for Melodic/Hypnotic Techno, Progressive House,
Trance, Psytrance, Breakbeat and Drum & Bass; 0.0 = gentle for the rest). The AI may
override it. The scorer sees the turnaround, because it is part of the render.
Code: `gates.pad_turnaround_ticks`, `render.turnaround_ticks`, `VoiceLeader.turnaround`;
device: `pad_turn` and `assign_pad_turn` in `genesis.nitro`.

## When a theory version is kept

A theory version is scored exactly like every other candidate and kept only if it scores
higher, so it can improve an idea but never replace a better one. Locks are respected:
a locked rotation or a locked pitch bank is never changed, AI Rhythm never touches the melody,
and New Melody never touches the rhythm. Theory versions count toward the 64-candidate limit.

## Measured (offline, local planner, 36 generations)

A theory version was chosen in 31 of 36 generations: a better rotation in 18, a revised melody
in 13. Over 12 AI Rhythm seeds, results still
used 5 different main grooves. This measures the scorer's preference only: **nobody has yet
listened to check that the music sounds better.** The genre targets come from the old
off-8th ranges and are not tuned on real songs.
