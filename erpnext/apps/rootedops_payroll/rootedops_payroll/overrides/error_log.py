"""Keep an error when Frappe cannot store its title (#360).

Frappe cuts an Error Log title to 140 characters and then sanitizes it. Escaping and closed tags
can make it longer again. Frappe 16 before 16.35 then fails in the database; later versions refuse
the length. Either way the log entry is lost, and the new exception hides the original one.
Titles often contain HTML, because Frappe uses the exception message as the title.
"""

import re

TITLE_LENGTH = 140


def plain_title(title):
    """Text without markup, which sanitizing leaves as it is."""
    text = re.sub(r"<[^<>]*>", " ", title)
    return " ".join(re.sub(r"[<>]", " ", text).split())[:TITLE_LENGTH] or "Error"


class RootedOpsErrorLogMixin:
    def _sanitize_content(self, *args, **kwargs):
        title = str(self.method or "")
        super()._sanitize_content(*args, **kwargs)
        if len(str(self.method or "")) <= TITLE_LENGTH:
            return
        # Frappe has already put a title it cut in front of the error.
        error = str(self.error or "")
        if not error.startswith(title):
            self.error = f"{title}\n{error}"
        self.method = plain_title(title)
