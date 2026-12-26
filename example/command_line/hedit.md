# hedit
`hedit` edits header of FITS file.

usage: im hedit [-h] [--value VALUE] [--text] [--comment COMMENT] [--delete] [--value-is-key] file key

positional arguments:
  file               A file path or pattern (e.g., "*.fits")
  key                Key for the header card

options:
  -h, --help         show this help message and exit
  --value VALUE      Value for the header card. Numbers are written as numbers, and T and F as logical values
  --text             Write the value as text, also if it is a number
  --comment COMMENT  Comment for the header card
  --delete           Delete the header card
  --value-is-key     Copy value form the card
