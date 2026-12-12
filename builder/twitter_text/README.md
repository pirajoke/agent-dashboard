# Vendored twitter-text-parser 3.0.0

This Python port of twitter-text is used for Art X's local post-length check.
The source is the [PyPI release](https://pypi.org/project/twitter-text-parser/3.0.0/)
at wheel SHA-256 `b36bd22e147db2234e79c73b021f10c3073e8c54f22b68c31696239b6917cdd3`.
See [LICENSE](LICENSE) and the notice in [the Unicode data](regexp/emoji-test.txt).

Local changes load the bundled emoji data through pathlib for system Python
and apply the existing URL prefix and DNS length restrictions before
expensive matching against dotted text.
