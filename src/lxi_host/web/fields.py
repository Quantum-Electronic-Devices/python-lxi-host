"""Parts of the HTML pages. Everything that comes from outside has to go through escape()."""

from collections.abc import Iterable, Sequence
from html import escape


def table(rows: Iterable[tuple[str, Iterable[str]]]) -> str:
    lines = [
        f'<tr><th scope="row">{escape(name)}</th><td>{"<br>".join(map(escape, values))}</td></tr>'
        for name, values in rows
    ]
    return "<table>\n" + "\n".join(lines) + "\n</table>\n"


def notice(mistakes: Sequence[str], *, is_saved: bool) -> str:
    """Tell what has happened to the form that was sent."""
    if mistakes:
        items = "".join(f"<li>{escape(mistake)}</li>" for mistake in mistakes)
        return f'<div role="alert"><p>Nothing was changed:</p><ul>{items}</ul></div>\n'
    return '<p role="status">The settings are saved.</p>\n' if is_saved else ""


def checkbox(name: str, label: str, is_checked: bool) -> str:
    checked = " checked" if is_checked else ""
    return (
        f'<p><label><input type="checkbox" name="{name}" value="on"{checked}> {label}</label></p>\n'
    )


def entry(name: str, label: str, value: str, hint: str) -> str:
    return (
        f'<p><label for="{name}">{label}</label>'
        f'<input id="{name}" name="{name}" value="{escape(value)}" aria-describedby="{name}-hint">'
        f'<small id="{name}-hint">{hint}</small></p>'
    )
