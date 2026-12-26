# align
`align` aligns FITS files.

usage: im align [-h] [--max-control-points MAX_CONTROL_POINTS] [--min-area MIN_AREA] file other output

## Positional Arguments:
  - **file**                  A file path or pattern (e.g., "*.fits")  
  - **other**                 FITS file or index of the reference (0 is the first image)  
  - **output**                Output directory  

## Options:
  - -h, --help                Show this help message and exit  
  - --max-control-points MAX_CONTROL_POINTS  
                            Maximum number of control points  
  - --min-area MIN_AREA       Minimum area  
