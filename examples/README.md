# Put your own cut cards here

Drop `.docx` files containing real cards you or your team have cut — a case, a
block file, a prep doc, anything. Then run:

    python -m pfcut.cli learn

## What gets read

The parser looks for a paragraph of 25+ words that contains underlined runs, and
treats it as a card body. It walks backward up to 3 paragraphs to find the cite
line (a short line containing a year) and takes the paragraph above that as the
tag.

From those it measures:

- your body font and size
- average tag length and card length
- what fraction of a body you underline
- what fraction you highlight

and keeps up to 24 complete cards as few-shot examples for the cutting agent.

## If nothing is found

`learn` will tell you it found files but no recognizable cards. That means your
docs use a different convention than the detector expects — say so and the
detector can be adjusted. Nothing here is hardcoded to one team's template.

Files in this directory are gitignored: your prep does not get committed.
