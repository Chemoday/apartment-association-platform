# 2026-11-30: Submitting a meter reading from a photo (epic E6)

A record of a planning session with the coding agent (Claude Code CLI) and an architect agent.
Documentation only. The design is in docs/epics/E6_METER_PHOTO_READING.md.

## 1. How we got here
- Epic E15 had just built a small AI layer for the translation of user content, with the rule
  that new AI capabilities plug in as narrow contracts. The owner asked whether the same model
  could read meters from photos.
- **The agent's first answer:** likely yes on clear photos, but the answer must stay a
  suggestion the resident confirms; the typical errors are a drum between two digits, the serial
  number read as the reading, glare and darkness, tariffs, and the integer and the fraction
  joined.
- **The owner confirmed the last one from experience:** the integer part and the fraction of
  water meters differ by colour (black or white against red), and other models joined them into
  one number.

## 2. The owner's flow
- The client sends a photo, the backend asks the external model, returns the digits, the
  resident confirms ("these are the numbers I want to submit"), and the existing reading flow
  runs. The owner asked to plan it, find the corner cases and document everything.

## 3. What the architect proposed
- Two steps (upload, then recognise a stored photo), so the rule "an AI input is only something
  stored that the caller may read" holds, retries are free and the photo is useful without the
  AI.
- The model describes the integer and the fraction separately; the server assembles the Decimal,
  repairs a joined fraction when exactly one split is plausible against the previous reading,
  and warns otherwise; the resident sees two boxes.
- The photo is kept with the reading as evidence (13 months, as E11 planned); `source` stays
  `RESIDENT` and the reading gets a `photo_id`, so accuracy can be measured by SQL.
- An evaluation on 10-20 real photos with thresholds decides go or no-go and the model before
  any endpoint is built; the first pull request (the capability and the evaluation tool) is
  harmless on a no-go.
- Twelve decisions for the owner, each with a recommended default (epic page section 9).

## 4. Open
- The owner's decisions D1-D12 and the photos for the evaluation.
