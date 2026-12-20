# Contributing

Issues and pull requests are welcome, especially reports from other Epson ESC/I-2 sheet-fed scanners
(README.md "Other scanners").

- Run the tests before you send a change: `python3 -m unittest discover -s tests -t .` (no scanner
  needed; install Pillow and `jpegtran` so none are skipped). The CI runs the same on every push.
- Keep the dependencies as they are: the Python standard library, pyusb, Pillow and `jpegtran`. The
  tool is meant for a Raspberry Pi Zero with 512 MB.
- A change to what is sent to the scanner or to the PDF must keep the scanner's JPEG data unchanged
  and should say which real scanner it was tried on. The tests pin the parameter block byte for
  byte; if you change it on purpose, say why.
- Contributions are accepted under the project's licence, GPL version 3 or (at your option) any later version (`GPL-3.0-or-later`, `LICENSE`).
