import os
from abc import ABC, abstractmethod
from typing import Literal

from domain.validators.section_exists import SectionNotExistsValidator

from tools.utils.markdown_utils import (
    clean_section_name,
    extract_markdown_section,
    find_all_sections,
    strip_duplicated_header,
)


# --- HELPER ---
_EOF_MARKER = "[EOF]"
_SKIP_MARKER_TEMPLATE = "[Text truncated: {skipped_chars} characters skipped at the beginning]"
_LIMIT_MARKER_TEMPLATE = "[Text truncated: limit {max_chars} characters exceeded]"


def _rendered_total(lines, line_numbers, start_line):
    """Total rendered length: every line plus its trailing newline slot."""
    total = 0
    for i, line in enumerate(lines, start_line):
        rendered = f"{i}: {line}" if line_numbers else line
        total += len(rendered) + 1
    return total


def _truncation_marker(skipped_chars):
    return _SKIP_MARKER_TEMPLATE.format(skipped_chars=skipped_chars)


def _collect_window(lines, skip_chars, max_chars, line_numbers, start_line, total_len):
    """Return (rendered_lines, hit_max_chars) for the window starting at skip_chars.

    hit_max_chars is True only when content remains beyond max_chars; an exact fit
    that consumes the remaining selection is not truncation.
    """
    res_lines = []
    input_cursor = 0
    for i, line in enumerate(lines, start_line):
        line_with_num = f"{i}: {line}" if line_numbers else line
        line_len = len(line_with_num) + 1
        if input_cursor + line_len <= skip_chars:
            input_cursor += line_len
            continue
        effective_line = line_with_num
        if input_cursor < skip_chars:
            effective_line = line_with_num[skip_chars - input_cursor :]
        res_lines.append(effective_line)
        input_cursor += line_len
        if max_chars is not None and max_chars > 0:
            visible = len("\n".join(res_lines))
            if visible > max_chars or (visible == max_chars and input_cursor < total_len):
                return res_lines, True
    return res_lines, False


def apply_read_filters(
    text: str,
    max_chars: int | None,
    skip_chars: int,
    line_numbers: bool,
    start_line: int = 1,
    direction: Literal["begin", "end"] = "begin",
) -> str:
    """Applies pagination (skip/max) and optional line numbering.
    If max_chars=0 or None — no limit is applied.

    If direction="end" and max_chars > 0, automatically calculates skip_chars
    so that the last max_chars characters of the result are returned.

    Paged reads (max_chars > 0) also append "[EOF]" whenever the returned
    window reaches the end of the selection (ADR-0057)."""
    lines = text.splitlines()
    total_len = _rendered_total(lines, line_numbers, start_line)
    is_paged = max_chars is not None and max_chars > 0

    if direction == "end" and is_paged:
        skip_chars = max(0, total_len - skip_chars - max_chars)

    if is_paged and total_len == 0:
        return _EOF_MARKER

    if is_paged and skip_chars > 0 and skip_chars >= total_len:
        return f"{_truncation_marker(total_len)}\n{_EOF_MARKER}"

    res_lines, hit_max = _collect_window(
        lines, skip_chars, max_chars, line_numbers, start_line, total_len
    )
    combined = "\n".join(res_lines)

    if hit_max:
        limit_marker = _LIMIT_MARKER_TEMPLATE.format(max_chars=max_chars)
        body = f"{combined[:max_chars]}\n{limit_marker}"
        if skip_chars > 0:
            return f"{_truncation_marker(skip_chars)}\n{body}"
        return body

    if skip_chars > 0:
        combined = f"{_truncation_marker(skip_chars)}\n{combined}"

    if is_paged:
        combined = f"{combined}\n{_EOF_MARKER}" if combined else _EOF_MARKER

    return combined


# --- BASE STRATEGIES ---
class ReadStrategy(ABC):
    @abstractmethod
    def read(self, project_path, **kwargs) -> str:
        pass

    @abstractmethod
    def validate(self, **kwargs):
        pass


class SaveStrategy(ABC):
    ALLOWED_FIELDS: set[str] = set()

    @abstractmethod
    def save(self, path: str, content: str, **kwargs) -> str:
        pass

    @abstractmethod
    def validate(self, content: str, **kwargs):
        pass

    @abstractmethod
    def transform(self, existing_content: str, new_content: str, **kwargs) -> str:
        """Applies a change to the content string and returns the result."""
        pass


def find_unknown_fields(strategy: SaveStrategy, explicit_fields: set[str]) -> str | None:
    """Check if caller supplied fields that strategy does not use.

    Returns formatted warning message or None. Never raises.
    Ignores framework fields (path, mode, extra_fields).
    """
    ignored_framework_fields = {"path", "mode", "extra_fields"}
    mode_name = type(strategy).__name__.removesuffix("Strategy").lower()

    if mode_name == "replacefile":
        mode_name = "replace_file"
    elif mode_name == "appendsection":
        mode_name = "append_section"
    elif mode_name == "replacesection":
        mode_name = "replace_section"
    elif mode_name == "replacechunk":
        mode_name = "replace_chunk"
    elif mode_name == "deletesection":
        mode_name = "delete_section"

    unknown = explicit_fields - strategy.ALLOWED_FIELDS - ignored_framework_fields

    if not unknown:
        return None

    sorted_unknown = sorted(list(unknown))
    fields_fmt = ", ".join(f"'{f}'" for f in sorted_unknown)
    return f"Field(s) {fields_fmt} are not used by write mode '{mode_name}' and were ignored."


# --- READ IMPLEMENTATIONS ---
class FullReadStrategy(ReadStrategy):
    def validate(self, **kwargs):
        pass

    def read(self, project_path, **kwargs) -> str:
        line_numbers = kwargs.get("line_numbers", False)
        if isinstance(project_path, str):
            if os.path.getsize(project_path) > 1024 * 1024 and not kwargs.get("force", False):
                raise ValueError("File too large (>1MB). Use mode='paged' or mode='lines'.")
            with open(project_path, encoding="utf-8-sig", errors="replace", newline="") as f:
                text = f.read()
        else:
            text = project_path.read()
            if len(text.encode("utf-8")) > 1024 * 1024 and not kwargs.get("force", False):
                raise ValueError("File too large (>1MB). Use mode='paged' or mode='lines'.")

        # max_chars, skip_chars, direction intentionally ignored — 'full' always returns 0..EOF.
        return apply_read_filters(text, None, 0, line_numbers, direction="begin")


class PagedReadStrategy(ReadStrategy):
    def validate(self, **kwargs):
        pass

    def read(self, project_path, **kwargs) -> str:
        max_chars = kwargs.get("max_chars", 10000)
        skip_chars = kwargs.get("skip_chars", 0)
        line_numbers = kwargs.get("line_numbers", False)
        direction = kwargs.get("direction", "begin")

        if isinstance(project_path, str):
            if (
                os.path.getsize(project_path) > 1024 * 1024
                and not skip_chars
                and not kwargs.get("force", False)
            ):
                raise ValueError(
                    "File too large (>1MB). Use pagination (skip_chars) or 'lines' mode."
                )
            with open(project_path, encoding="utf-8-sig", errors="replace", newline="") as f:
                text = f.read()
        else:
            text = project_path.read()
            if (
                len(text.encode("utf-8")) > 1024 * 1024
                and not skip_chars
                and not kwargs.get("force", False)
            ):
                raise ValueError(
                    "File too large (>1MB). Use pagination (skip_chars) or 'lines' mode."
                )

        return apply_read_filters(text, max_chars, skip_chars, line_numbers, direction=direction)


class SectionReadStrategy(ReadStrategy):
    def validate(self, **kwargs):
        if not kwargs.get("section_name"):
            raise ValueError("Mode 'section' (read) requires 'section_name'.")

    def read(self, project_path, **kwargs) -> str:
        self.validate(**kwargs)
        section_name = kwargs.get("section_name")

        if isinstance(project_path, str):
            with open(project_path, encoding="utf-8-sig", errors="replace", newline="") as f:
                content = f.read()
            rel_name = os.path.basename(project_path)
        else:
            content = project_path.read()
            rel_name = project_path.relative_path

        section_text, start_pos, _ = extract_markdown_section(content, section_name)
        if section_text is None:
            raise ValueError(f"Section '{section_name}' not found in {rel_name}.")

        # Determine the start line of the section relative to the beginning of the file
        start_line = content[:start_pos].count("\n") + 1
        return apply_read_filters(
            section_text,
            None,
            kwargs.get("skip_chars", 0),
            kwargs.get("line_numbers", False),
            start_line=start_line,
            direction=kwargs.get("direction", "begin"),
        )


class LinesReadStrategy(ReadStrategy):
    def validate(self, **kwargs):
        if "start_line" not in kwargs and "end_line" not in kwargs:
            raise ValueError("Mode 'lines' (read) requires 'start_line' or 'end_line'.")

    def read(self, project_path, **kwargs) -> str:
        self.validate(**kwargs)
        start_line = kwargs.get("start_line", 1)
        end_line = kwargs.get("end_line")

        lines = []
        if isinstance(project_path, str):
            with open(project_path, encoding="utf-8-sig", errors="replace", newline="") as f:
                for i, line in enumerate(f, 1):
                    if i >= start_line:
                        lines.append(line.rstrip("\n"))
                    if end_line and i >= end_line:
                        break
        else:
            for i, line in enumerate(project_path.read_lines(), 1):
                if i >= start_line:
                    lines.append(line.rstrip("\n"))
                if end_line and i >= end_line:
                    break

        text = "\n".join(lines)
        return apply_read_filters(
            text,
            None,
            kwargs.get("skip_chars", 0),
            kwargs.get("line_numbers", False),
            start_line=start_line,
            direction=kwargs.get("direction", "begin"),
        )


# --- SAVE IMPLEMENTATIONS ---


class ReplaceFileStrategy(SaveStrategy):
    ALLOWED_FIELDS = {"content"}

    def validate(self, content: str, **kwargs):
        if not content.strip():
            raise ValueError("Mode 'replace_file' requires non-empty content.")

    def transform(self, existing_content: str, new_content: str, **kwargs) -> str:
        self.validate(new_content, **kwargs)
        return new_content

    def save(self, path: str, content: str, **kwargs) -> str:
        new_content = self.transform("", content, **kwargs)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            f.write(new_content)
        return f"Artifact {os.path.basename(path)} fully overwritten."


class AppendSectionStrategy(SaveStrategy):
    ALLOWED_FIELDS = {"content", "section_name", "header_level"}

    def validate(self, content: str, **kwargs):
        if not kwargs.get("section_name"):
            raise ValueError("Mode 'append_section' (write) requires 'section_name'.")
        if not content.strip():
            raise ValueError("Mode 'append_section' requires non-empty content.")

    def transform(self, existing_content: str, new_content: str, **kwargs) -> str:
        self.validate(new_content, **kwargs)
        section_name = kwargs.get("section_name")
        header_level = kwargs.get("header_level", 2)

        clean_name = clean_section_name(section_name)
        SectionNotExistsValidator(existing_content, clean_name, "in-memory-file").validate()

        new_content = strip_duplicated_header(new_content, clean_name)
        header = f"\n\n{'#' * header_level} {clean_name}\n"

        return existing_content.rstrip() + header + new_content + "\n"

    def save(self, path: str, content: str, **kwargs) -> str:
        existing_content = ""
        if os.path.exists(path):
            with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
                existing_content = f.read()

        final_content = self.transform(existing_content, content, **kwargs)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            f.write(final_content)
        return (
            f"Section '{clean_section_name(kwargs.get('section_name'))}' appended to end of file."
        )


class ReplaceSectionStrategy(SaveStrategy):
    ALLOWED_FIELDS = {"content", "section_name", "header_level"}

    def validate(self, content: str, **kwargs):
        if not kwargs.get("section_name"):
            raise ValueError("Mode 'replace_section' (write) requires 'section_name'.")
        if not content.strip():
            raise ValueError("Mode 'replace_section' requires non-empty content.")

    def transform(self, existing_content: str, new_content: str, **kwargs) -> str:
        self.validate(new_content, **kwargs)
        section_name = kwargs.get("section_name")
        header_level = kwargs.get("header_level", 2)

        clean_name = clean_section_name(section_name)
        ranges = find_all_sections(existing_content, clean_name)
        if not ranges:
            raise ValueError(f"Section '{section_name}' not found.")
        if len(ranges) > 1:
            raise ValueError(f"Multiple sections named '{section_name}' found. Fix manually.")

        start, end = ranges[0]
        new_content = strip_duplicated_header(new_content, clean_name)
        header = f"\n\n{'#' * header_level} {clean_name}\n"

        return (
            existing_content[:start].rstrip()
            + header
            + new_content
            + "\n"
            + existing_content[end:].lstrip()
        )

    def save(self, path: str, content: str, **kwargs) -> str:
        with open(path, encoding="utf-8", errors="replace") as f:
            existing_content = f.read()

        final_content = self.transform(existing_content, content, **kwargs)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            f.write(final_content)
        return f"Section '{clean_section_name(kwargs.get('section_name'))}' successfully updated."


class ReplaceChunkStrategy(SaveStrategy):
    ALLOWED_FIELDS = {"content", "start_line", "end_line"}

    def validate(self, content: str, **kwargs):
        if "start_line" not in kwargs or "end_line" not in kwargs:
            raise ValueError("Mode 'replace_chunk' REQUIRES start_line and end_line (1-indexed).")

    def transform(self, existing_content: str, new_content: str, **kwargs) -> str:
        self.validate(new_content, **kwargs)
        start_line = kwargs.get("start_line")
        end_line = kwargs.get("end_line")
        effective_end = end_line if end_line is not None else start_line

        lines = existing_content.splitlines(keepends=True)
        if existing_content and not existing_content.endswith("\n"):
            if lines:
                lines[-1] += "\n"

        if start_line < 1 or start_line > len(lines) + 1:
            raise ValueError(f"Invalid start line: {start_line}. File has {len(lines)} lines.")

        pre = lines[: start_line - 1]
        post = lines[effective_end:]

        if new_content and not new_content.endswith("\n"):
            new_content += "\n"

        return "".join(pre) + new_content + "".join(post)

    def save(self, path: str, content: str, **kwargs) -> str:
        with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
            existing_content = f.read()

        final_content = self.transform(existing_content, content, **kwargs)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            f.write(final_content)
        return (
            f"Line range {kwargs.get('start_line')}-{kwargs.get('end_line')} successfully replaced."
        )


class PatchStrategy(SaveStrategy):
    ALLOWED_FIELDS = {"content", "new_str", "old_str"}

    def validate(self, content: str, **kwargs):
        if "old_str" not in kwargs or kwargs["old_str"] is None:
            raise ValueError("Mode 'patch' requires 'old_str'.")
        if not content.strip():
            raise ValueError("Mode 'patch' requires non-empty replacement content.")

    def transform(self, existing_content: str, new_content: str, **kwargs) -> str:
        self.validate(new_content, **kwargs)
        old_str = kwargs.get("old_str")

        count = existing_content.count(old_str)
        if count == 0:
            raise ValueError("Patch target string not found.")
        if count > 1:
            raise ValueError(f"Patch target string found {count} times. The match must be unique.")

        return existing_content.replace(old_str, new_content)

    def save(self, path: str, content: str, **kwargs) -> str:
        with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
            existing_content = f.read()

        final_content = self.transform(existing_content, content, **kwargs)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            f.write(final_content)

        return f"Artifact {os.path.basename(path)} successfully updated (patch applied)."


class DeleteSectionStrategy(SaveStrategy):
    ALLOWED_FIELDS = {"section_name"}

    def validate(self, content: str, **kwargs):
        if not kwargs.get("section_name"):
            raise ValueError("Mode 'delete_section' requires 'section_name'.")

    def transform(self, existing_content: str, new_content: str, **kwargs) -> str:
        self.validate(new_content, **kwargs)
        section_name = kwargs.get("section_name")
        clean_name = clean_section_name(section_name)
        ranges = find_all_sections(existing_content, clean_name)

        if not ranges:
            raise ValueError(f"Section '{section_name}' not found.")
        if len(ranges) > 1:
            raise ValueError(f"Multiple sections named '{section_name}' found. Delete manually.")

        start, end = ranges[0]
        return (
            existing_content[:start].rstrip() + "\n\n" + existing_content[end:].lstrip()
        ).strip() + "\n"

    def save(self, path: str, content: str, **kwargs) -> str:
        with open(path, encoding="utf-8", errors="replace") as f:
            existing_content = f.read()

        final_content = self.transform(existing_content, content, **kwargs)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            f.write(final_content)

        return f"Section '{clean_section_name(kwargs.get('section_name'))}' successfully deleted."


# --- FACTORY ---
class ArtifactStrategyFactory:
    _read_map = {
        "full": FullReadStrategy(),
        "paged": PagedReadStrategy(),
        "section": SectionReadStrategy(),
        "lines": LinesReadStrategy(),
    }
    _save_map = {
        "replace_file": ReplaceFileStrategy(),
        "create": ReplaceFileStrategy(),
        "new": ReplaceFileStrategy(),
        "replace_section": ReplaceSectionStrategy(),
        "append_section": AppendSectionStrategy(),
        "replace_chunk": ReplaceChunkStrategy(),
        "patch": PatchStrategy(),
        "delete_section": DeleteSectionStrategy(),
    }

    @classmethod
    def get_read_strategy(cls, mode: str) -> ReadStrategy:
        strategy = cls._read_map.get(mode)
        if not strategy:
            raise ValueError(f"Unknown read mode: {mode}")
        return strategy

    @classmethod
    def get_save_strategy(cls, mode: str) -> SaveStrategy:
        strategy = cls._save_map.get(mode)
        if not strategy:
            raise ValueError(f"Unknown write mode: {mode}")
        return strategy
