"""Windows global-hotkey command box."""

import importlib
import queue
import threading
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any

from .. import platform
from ..core.engine import answer, run_chain
from ..core.intent import Intent
from ..core.result import Ask, Result
from ..platform.base import Platform, PlatformError

_BOX_WIDTH = 600
_BOX_HEIGHT = 112
_OUTPUT_HEIGHT = 340
_CARD_PADDING = 24
_CORNER_RADIUS = 28
_POLL_INTERVAL_MS = 20
_PANEL_COLORS = {
    "card": "#1b1d22",
    "entry": "#292c32",
    "text": "#f2f3f5",
    "muted": "#aeb4bd",
}
_THEME_COLORS = {
    name: _PANEL_COLORS for name in ("frosted", "mist", "dim")
}
_BOX_TEXT_COLORS = {
    "glass": "#ffffff",
    "smoke": "#f2f3f5",
    "pearl": "#ffffff",
}
_INPUT_FONT = ("Segoe UI", 15)
_OUTPUT_FONT = ("Segoe UI", 10)
_IMAGING_INSTALL_HINT = (
    "To enable image themes, npm installs can run 'py -3 -m pip install Pillow' "
    "(or 'python -m pip install Pillow'); "
    "pipx installs can run 'pipx inject shelly Pillow'."
)


@dataclass
class _PendingQuestion:
    ask: Ask
    reply: str = ""
    cancelled: bool = False
    ready: threading.Event = field(default_factory=threading.Event)


_OverlayPayload = _PendingQuestion | str | None


def _backdrop_fallback_message(theme: str, reason: str) -> str:
    return (
        f"{theme.title()} theme unavailable ({reason}); using dim. "
        f"{_IMAGING_INSTALL_HINT}"
    )


def _box_fallback_message(theme: str, reason: str) -> str:
    return (
        f"{theme.title()} box unavailable ({reason}); using solid smoke. "
        f"{_IMAGING_INSTALL_HINT}"
    )


def run_overlay(
    system: Platform | None = None,
    tkinter_module: ModuleType | None = None,
    *,
    background_token: str | None = None,
) -> int:
    from ..platform import windows_overlay

    system = system or platform.current()
    events: queue.Queue[tuple[str, _OverlayPayload]] = queue.Queue()
    hotkey = None
    root = None
    tk = tkinter_module
    exit_code = 0
    background_ready = False

    def report_error(message: str, error: BaseException | None = None) -> None:
        if background_token is None:
            print(message)
            return
        if not background_ready:
            try:
                windows_overlay._write_start_status(
                    background_token, False, message
                )
            except (OSError, ValueError) as status_error:
                windows_overlay.log_overlay_error(
                    "Couldn't report background startup failure", status_error
                )
        windows_overlay.log_overlay_error(
            "Background overlay error",
            error if error is not None else message,
        )

    try:
        windows_overlay.enable_per_monitor_dpi_awareness()
        hotkey = system.create_overlay_hotkey(lambda: events.put(("toggle", None)))
        hotkey.start()
        if hotkey.error is not None:
            raise hotkey.error
        listener = hotkey
        tk = tkinter_module or importlib.import_module("tkinter")

        image_modules = windows_overlay.load_overlay_imaging()
        theme = windows_overlay.get_overlay_theme()
        box_theme = windows_overlay.get_overlay_box_theme()
        ui_root = tk.Tk()
        root = ui_root
        ui_root.withdraw()
        if background_token is not None:
            ui_root.report_callback_exception = (
                lambda exception, _value, _traceback: windows_overlay.log_overlay_error(
                    "Overlay UI callback failed",
                    getattr(exception, "__name__", "TkError"),
                )
            )
        window = tk.Toplevel(ui_root)
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        palette = _THEME_COLORS[theme]
        window.configure(bg=palette["card"])
        body = tk.Frame(
            window,
            bg=palette["card"],
            bd=0,
            highlightthickness=0,
        )
        body.pack(fill="both", expand=True, padx=_CARD_PADDING, pady=_CARD_PADDING)
        entry = tk.Entry(
            body,
            font=_INPUT_FONT,
            bg=palette["entry"],
            fg=palette["text"],
            insertbackground=palette["text"],
            relief="flat",
            bd=0,
            highlightthickness=0,
        )
        entry.pack(fill="both", expand=True, padx=10, pady=8)

        output_frame = tk.Frame(body, bg=palette["card"])
        hint = tk.Label(
            output_frame,
            text="",
            anchor="e",
            bg=palette["card"],
            fg=palette["muted"],
            font=("Segoe UI", 9),
        )
        output = tk.Text(
            output_frame,
            wrap="word",
            height=6,
            state="disabled",
            bg=palette["card"],
            fg=palette["text"],
            insertbackground=palette["text"],
            selectbackground="#49688d",
            font=_OUTPUT_FONT,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            padx=6,
            pady=8,
        )
        scrollbar = tk.Scrollbar(
            output_frame, orient="vertical", command=output.yview
        )
        hint.pack(side="bottom", fill="x")
        output.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        backdrop = tk.Toplevel(ui_root)
        backdrop.withdraw()
        backdrop.overrideredirect(True)
        backdrop.attributes("-topmost", True)
        backdrop.configure(bg="#000000")
        backdrop_label = tk.Label(
            backdrop, image="", bg="#000000", borderwidth=0, highlightthickness=0
        )
        backdrop_label.pack(fill="both", expand=True)

        visible = False
        active_work_area: tuple[int, int, int, int] | None = None
        output_visible = False
        busy = False
        closing = False
        pending_question: _PendingQuestion | None = None
        history: list[str] = []
        history_index = 0
        overlay_error: PlatformError | None = None
        open_results: dict[int, tuple[bool, bool]] = {}
        open_results_lock = threading.Lock()
        backdrop_image = None
        imaging_warning_sent = False
        box_warning_sent = False
        panel_canvas: Any | None = None
        panel_mode = False
        panel_surface = None
        panel_image_item = None
        panel_scroll_offset = 0
        panel_entry_start = 0
        panel_output_source: str | None = None
        panel_output_lines: list[str] = []
        panel_select_anchor: int | None = None
        panel_selecting = False
        panel_scroll_dragging = False

        def update_scroll_hint(_first=None, last=None) -> None:
            if last is None:
                _first, last = output.yview()
            hint.configure(text="PgDn for more" if float(last) < 1.0 else "")

        def output_scrolled(first, last) -> None:
            scrollbar.set(first, last)
            update_scroll_hint(first, last)

        output.configure(yscrollcommand=output_scrolled)

        def apply_theme(name: str) -> None:
            nonlocal theme, palette
            theme = name
            palette = _THEME_COLORS[name]
            window.configure(bg=palette["card"])
            body.configure(bg=palette["card"])
            output_frame.configure(bg=palette["card"])
            entry.configure(
                bg=palette["entry"],
                fg=palette["text"],
                insertbackground=palette["text"],
            )
            output.configure(
                bg=palette["card"],
                fg=palette["text"],
                insertbackground=palette["text"],
            )
            hint.configure(bg=palette["card"], fg=palette["muted"])

        def measure_panel_text(text: str, font: tuple[str, int]) -> int:
            if not text:
                return 0
            item = panel_canvas.create_text(
                0, 0, text=text, font=font, anchor="nw", tags=("panel-measure",)
            )
            bounds = panel_canvas.bbox(item)
            panel_canvas.delete(item)
            return 0 if bounds is None else bounds[2] - bounds[0]

        def wrap_panel_text(text: str, width: int) -> list[str]:
            lines: list[str] = []
            for paragraph in text.splitlines() or [""]:
                if not paragraph:
                    lines.append("")
                    continue
                remaining = paragraph
                while measure_panel_text(remaining, _OUTPUT_FONT) > width:
                    low, high = 1, len(remaining)
                    while low < high:
                        middle = (low + high + 1) // 2
                        if measure_panel_text(
                            remaining[:middle], _OUTPUT_FONT
                        ) <= width:
                            low = middle
                        else:
                            high = middle - 1
                    split_at = low
                    boundary = remaining.rfind(" ", 0, split_at + 1)
                    if boundary > 0:
                        split_at = boundary
                    lines.append(remaining[:split_at])
                    remaining = remaining[split_at:].lstrip()
                lines.append(remaining)
            return lines

        def current_panel_output_lines() -> list[str]:
            nonlocal panel_output_source, panel_output_lines
            content = output.get("1.0", "end-1c")
            if content != panel_output_source:
                panel_output_source = content
                panel_output_lines = wrap_panel_text(content, _BOX_WIDTH - 56)
            return panel_output_lines

        def render_panel() -> None:
            nonlocal panel_scroll_offset, panel_entry_start
            if not panel_mode or panel_canvas is None:
                return
            panel_canvas.delete("panel-content")
            width = _BOX_WIDTH
            height = _OUTPUT_HEIGHT if output_visible else _BOX_HEIGHT
            foreground = _BOX_TEXT_COLORS[box_theme]

            if box_theme == "glass":
                # A smoothed polygon that follows the rounded window edge.
                left = top = 1
                right, bottom_edge = width - 2, height - 2
                r = _CORNER_RADIUS
                panel_canvas.create_polygon(
                    left + r, top, left + r, top, right - r, top, right - r, top,
                    right, top, right, top + r, right, top + r,
                    right, bottom_edge - r, right, bottom_edge - r,
                    right, bottom_edge, right - r, bottom_edge,
                    right - r, bottom_edge, left + r, bottom_edge,
                    left + r, bottom_edge, left, bottom_edge,
                    left, bottom_edge - r, left, bottom_edge - r,
                    left, top + r, left, top + r, left, top,
                    smooth=True, fill="", outline="#f4fbff", width=1,
                    tags=("panel-content",),
                )

            text = entry.get()
            selected = entry.selection_present()
            if selected:
                raw_selection_start = entry.index("sel.first")
                raw_selection_end = entry.index("sel.last")
            else:
                raw_selection_start = raw_selection_end = entry.index("insert")

            input_x, input_y = 24, 22
            input_width = width - 48
            cursor_index = entry.index("insert")
            panel_entry_start = min(panel_entry_start, cursor_index)
            if measure_panel_text(
                text[panel_entry_start:cursor_index], _INPUT_FONT
            ) > input_width - 16:
                low, high = panel_entry_start, cursor_index
                while low < high:
                    middle = (low + high) // 2
                    if measure_panel_text(
                        text[middle:cursor_index], _INPUT_FONT
                    ) <= input_width - 16:
                        high = middle
                    else:
                        low = middle + 1
                panel_entry_start = low
            while panel_entry_start > 0 and measure_panel_text(
                text[panel_entry_start - 1:cursor_index], _INPUT_FONT
            ) <= input_width - 16:
                panel_entry_start -= 1
            panel_entry_end = panel_entry_start
            while (
                panel_entry_end < len(text)
                and measure_panel_text(
                    text[panel_entry_start:panel_entry_end + 1], _INPUT_FONT
                ) <= input_width
            ):
                panel_entry_end += 1
            visible_text = text[panel_entry_start:panel_entry_end]
            selection_start = max(
                0, min(len(visible_text), raw_selection_start - panel_entry_start)
            )
            selection_end = max(
                selection_start,
                min(len(visible_text), raw_selection_end - panel_entry_start),
            )
            before = visible_text[:selection_start]
            selected_text = visible_text[selection_start:selection_end]
            after = visible_text[selection_end:]
            before_width = measure_panel_text(before, _INPUT_FONT)
            selected_width = measure_panel_text(selected_text, _INPUT_FONT)
            if selected:
                panel_canvas.create_rectangle(
                    input_x + before_width,
                    input_y,
                    input_x + before_width + selected_width,
                    input_y + 27,
                    fill="#49688d",
                    outline="",
                    tags=("panel-content",),
                )
            cursor_x = input_x + measure_panel_text(
                visible_text[:max(0, cursor_index - panel_entry_start)],
                _INPUT_FONT,
            )
            if before:
                draw_panel_text(before, input_x, input_y, _INPUT_FONT, foreground)
            if selected_text:
                draw_panel_text(
                    selected_text,
                    input_x + before_width,
                    input_y,
                    _INPUT_FONT,
                    "#ffffff",
                )
            if after:
                draw_panel_text(
                    after,
                    input_x + before_width + selected_width,
                    input_y,
                    _INPUT_FONT,
                    foreground,
                )
            if not text:
                cursor_x = input_x
            panel_canvas.create_line(
                cursor_x, input_y + 1, cursor_x, input_y + 25,
                fill=foreground, width=1, tags=("panel-content",),
            )

            if output_visible:
                lines = current_panel_output_lines()
                output_top = 76
                line_height = 18
                bottom = height - 30
                visible_lines = max(1, (bottom - output_top) // line_height)
                max_offset = max(0, len(lines) - visible_lines)
                panel_scroll_offset = max(
                    0, min(panel_scroll_offset, max_offset)
                )
                shown = lines[
                    panel_scroll_offset:panel_scroll_offset + visible_lines
                ]
                for index, line in enumerate(shown):
                    draw_panel_text(
                        line,
                        24,
                        output_top + index * line_height,
                        _OUTPUT_FONT,
                        foreground,
                    )
                if panel_scroll_offset < max_offset:
                    panel_canvas.create_text(
                        width - 18,
                        height - 16,
                        text="PgDn for more",
                        font=("Segoe UI", 9),
                        fill="#d7dce3",
                        anchor="e",
                        tags=("panel-content",),
                    )
                if max_offset:
                    track_top = output_top
                    track_height = bottom - output_top
                    thumb_height = max(
                        16,
                        int(track_height * visible_lines / len(lines)),
                    )
                    thumb_y = track_top + int(
                        (track_height - thumb_height)
                        * panel_scroll_offset / max_offset
                    )
                    panel_canvas.create_rectangle(
                        width - 7, thumb_y, width - 4, thumb_y + thumb_height,
                        fill="#d7dce3", outline="",
                        tags=("panel-content",),
                    )

        def draw_panel_text(
            text: str,
            x: int,
            y: int,
            font: tuple[str, int],
            foreground: str,
        ) -> None:
            if box_theme == "pearl":
                for offset, color in (
                    ((1, 1), "#20242a"),
                    ((2, 2), "#343a43"),
                ):
                    panel_canvas.create_text(
                        x + offset[0], y + offset[1], text=text, font=font,
                        fill=color, anchor="nw", tags=("panel-content",),
                    )
            elif box_theme == "glass":
                panel_canvas.create_text(
                    x + 1, y + 1, text=text, font=font,
                    fill="#20242a", anchor="nw", tags=("panel-content",),
                )
            panel_canvas.create_text(
                x, y, text=text, font=font, fill=foreground, anchor="nw",
                tags=("panel-content",),
            )

        def panel_input_index(x: int) -> int:
            text = entry.get()
            relative_x = max(0, x - 24)
            visible_text = text[panel_entry_start:]
            for index in range(len(visible_text) + 1):
                if measure_panel_text(
                    visible_text[:index], _INPUT_FONT
                ) >= relative_x:
                    return panel_entry_start + index
            return min(
                len(text),
                panel_entry_start + len(visible_text),
            )

        def on_panel_click(event):
            nonlocal panel_select_anchor, panel_selecting, panel_scroll_dragging
            if event.y < 55:
                entry.focus_set()
                index = panel_input_index(event.x)
                entry.icursor(index)
                entry.selection_range(index, index)
                panel_select_anchor = index
                panel_selecting = True
                render_panel()
                return "break"
            if output_visible and event.x >= _BOX_WIDTH - 16:
                panel_scroll_dragging = True
                scroll_panel_to_y(event.y)
                return "break"
            return None

        def on_panel_drag(event):
            if panel_scroll_dragging:
                scroll_panel_to_y(event.y)
                return "break"
            if panel_selecting and panel_select_anchor is not None:
                index = panel_input_index(event.x)
                entry.selection_range(
                    min(panel_select_anchor, index),
                    max(panel_select_anchor, index),
                )
                entry.icursor(index)
                render_panel()
                return "break"
            return None

        def on_panel_release(_event):
            nonlocal panel_selecting, panel_scroll_dragging
            panel_selecting = False
            panel_scroll_dragging = False
            return None

        def scroll_panel(amount: int) -> str:
            nonlocal panel_scroll_offset
            if not panel_mode or not output_visible:
                return "break"
            lines = current_panel_output_lines()
            visible_lines = max(1, (_OUTPUT_HEIGHT - 30 - 76) // 18)
            max_offset = max(0, len(lines) - visible_lines)
            panel_scroll_offset = max(
                0, min(panel_scroll_offset + amount, max_offset)
            )
            render_panel()
            return "break"

        def scroll_panel_to_y(y: int) -> None:
            nonlocal panel_scroll_offset
            if not output_visible:
                return
            lines = current_panel_output_lines()
            visible_lines = max(1, (_OUTPUT_HEIGHT - 106) // 18)
            max_offset = max(0, len(lines) - visible_lines)
            track_top = 76
            track_height = _OUTPUT_HEIGHT - 30 - track_top
            fraction = min(
                1.0, max(0.0, (y - track_top) / max(1, track_height))
            )
            panel_scroll_offset = round(fraction * max_offset)
            render_panel()

        def ensure_panel_canvas() -> None:
            nonlocal panel_canvas
            if panel_canvas is not None:
                return
            panel_canvas = tk.Canvas(
                body,
                bg=palette["card"],
                bd=0,
                highlightthickness=0,
            )
            panel_canvas.bind("<Button-1>", on_panel_click)
            panel_canvas.bind("<B1-Motion>", on_panel_drag)
            panel_canvas.bind("<ButtonRelease-1>", on_panel_release)
            panel_canvas.bind(
                "<MouseWheel>",
                lambda event: scroll_panel(-1 if event.delta > 0 else 1),
            )
            panel_canvas.bind("<Button-4>", lambda _event: scroll_panel(-1))
            panel_canvas.bind("<Button-5>", lambda _event: scroll_panel(1))

        def activate_panel(surface, height: int) -> None:
            nonlocal panel_mode, panel_surface, panel_image_item
            ensure_panel_canvas()
            if not panel_mode:
                entry.pack_forget()
                entry.place(x=0, y=0, width=1, height=1)
                output_frame.pack_forget()
                output_frame.place(x=0, y=0, width=1, height=1)
                body.pack_configure(padx=0, pady=0)
                panel_canvas.place(x=0, y=0, relwidth=1, relheight=1)
                panel_mode = True
            panel_surface = surface
            if panel_image_item is not None:
                panel_canvas.delete(panel_image_item)
            panel_image_item = panel_canvas.create_image(
                0, 0, image=panel_surface, anchor="nw", tags=("panel-image",)
            )
            panel_canvas.tag_lower(panel_image_item)
            panel_canvas.coords(
                panel_image_item, 0, -(max(0, _OUTPUT_HEIGHT - height) // 2)
            )
            render_panel()

        def deactivate_panel() -> None:
            nonlocal panel_mode, panel_surface, panel_image_item
            if not panel_mode:
                return
            panel_canvas.place_forget()
            panel_canvas.delete("panel-image")
            panel_canvas.delete("panel-content")
            panel_image_item = None
            panel_surface = None
            entry.place_forget()
            entry.pack(fill="both", expand=True, padx=10, pady=8)
            output_frame.place_forget()
            if output_visible:
                output_frame.pack(
                    fill="both", expand=True, padx=12, pady=(0, 10)
                )
            body.pack_configure(padx=_CARD_PADDING, pady=_CARD_PADDING)
            panel_mode = False

        def refresh_panel_input(_event=None) -> None:
            if panel_mode:
                ui_root.after_idle(render_panel)

        def position(
            height: int,
            work_area: tuple[int, int, int, int] | None = None,
        ) -> None:
            nonlocal active_work_area
            if work_area is None:
                work_area = active_work_area
            if work_area is None:
                work_area = system.overlay_work_area(
                    ui_root.winfo_pointerx(), ui_root.winfo_pointery()
                )
            active_work_area = work_area
            left, top, right, bottom = active_work_area
            x = left + (right - left - _BOX_WIDTH) // 2
            y = top + (bottom - top - height) // 2
            windows_overlay.place_overlay_window(
                window, x, y, _BOX_WIDTH, height
            )
            windows_overlay.round_overlay_window(
                window, _BOX_WIDTH, height, _CORNER_RADIUS
            )
            if panel_mode and panel_image_item is not None:
                panel_canvas.coords(
                    panel_image_item,
                    0,
                    -(max(0, _OUTPUT_HEIGHT - height) // 2),
                )

        def hide() -> None:
            nonlocal visible, backdrop_image, active_work_area
            nonlocal panel_surface, panel_image_item
            window.withdraw()
            backdrop.withdraw()
            backdrop_label.configure(image="")
            backdrop_image = None
            if panel_canvas is not None:
                panel_canvas.delete("panel-image")
                panel_image_item = None
                panel_surface = None
            active_work_area = None
            visible = False

        def hide_if_focus_left() -> None:
            if not visible:
                return
            focused = window.focus_get()
            if focused is None or focused.winfo_toplevel() is not window:
                hide()

        def on_focus_out(_event=None) -> None:
            if visible:
                ui_root.after_idle(hide_if_focus_left)

        def on_backdrop_click(_event=None):
            hide()
            return "break"

        def reveal() -> bool:
            nonlocal visible, overlay_error, backdrop_image, box_theme
            nonlocal imaging_warning_sent, box_warning_sent, image_modules
            if not visible:
                try:
                    theme = windows_overlay.get_overlay_theme()
                    box_theme = windows_overlay.get_overlay_box_theme()
                    apply_theme(theme)
                    pointer_x, pointer_y = (
                        ui_root.winfo_pointerx(),
                        ui_root.winfo_pointery(),
                    )
                    bounds = system.overlay_monitor_bounds(pointer_x, pointer_y)
                    work_area = system.overlay_work_area(pointer_x, pointer_y)
                    height = _OUTPUT_HEIGHT if output_visible else _BOX_HEIGHT
                    position(height, work_area)
                    left, top, right, bottom = bounds
                    windows_overlay.place_overlay_window(
                        backdrop,
                        left,
                        top,
                        right - left,
                        bottom - top,
                    )
                    backdrop_label.configure(image="")
                    backdrop_image = None
                    warning = None
                    box_warning = None
                    if theme in {"frosted", "mist"} and image_modules is None:
                        image_modules = windows_overlay.load_overlay_imaging()

                    screenshot = None
                    screenshot_error = (
                        "screen capture unavailable"
                        if image_modules is not None
                        else "Pillow isn't installed"
                    )
                    if image_modules is not None:
                        try:
                            screenshot = windows_overlay.capture_overlay_screenshot(
                                image_modules, bounds
                            )
                        except (
                            OSError,
                            RuntimeError,
                            TypeError,
                            ValueError,
                            tk.TclError,
                        ) as error:
                            screenshot_error = str(error)

                    if theme in {"frosted", "mist"}:
                        if image_modules is None:
                            warning = _backdrop_fallback_message(
                                theme, "Pillow isn't installed"
                            )
                        else:
                            try:
                                photo = windows_overlay.capture_overlay_backdrop(
                                    image_modules,
                                    bounds,
                                    master=ui_root,
                                    theme=theme,
                                    screenshot=screenshot,
                                )
                                backdrop_label.configure(image=photo)
                            except (
                                OSError,
                                RuntimeError,
                                TypeError,
                                ValueError,
                                tk.TclError,
                            ) as error:
                                warning = _backdrop_fallback_message(
                                    theme, str(error)
                                )
                            else:
                                backdrop_image = photo

                    box_surface = None
                    if screenshot is not None and image_modules is not None:
                        work_left, work_top, work_right, work_bottom = work_area
                        box_left = work_left + (
                            work_right - work_left - _BOX_WIDTH
                        ) // 2
                        box_top = work_top + (
                            work_bottom - work_top - _OUTPUT_HEIGHT
                        ) // 2
                        try:
                            box_surface = windows_overlay.capture_overlay_box_image(
                                image_modules,
                                screenshot,
                                bounds,
                                (
                                    box_left,
                                    box_top,
                                    box_left + _BOX_WIDTH,
                                    box_top + _OUTPUT_HEIGHT,
                                ),
                                master=ui_root,
                                theme=box_theme,
                            )
                        except (
                            OSError,
                            RuntimeError,
                            TypeError,
                            ValueError,
                            tk.TclError,
                        ) as error:
                            screenshot_error = str(error)
                    if box_surface is None:
                        deactivate_panel()
                        if box_theme in {"glass", "pearl"}:
                            reason = (
                                screenshot_error
                                if image_modules is not None
                                else "Pillow isn't installed"
                            )
                            box_warning = _box_fallback_message(
                                box_theme, reason
                            )
                    else:
                        activate_panel(box_surface, height)

                    if warning is not None:
                        apply_theme("dim")
                        backdrop.configure(bg="#000000")
                        backdrop.attributes("-alpha", 0.31)
                        if not imaging_warning_sent:
                            events.put(("message", warning))
                            imaging_warning_sent = True
                    elif theme == "dim":
                        backdrop.configure(bg="#000000")
                        backdrop.attributes("-alpha", 0.31)
                    else:
                        backdrop.attributes("-alpha", 1.0)
                    if box_warning is not None and not box_warning_sent:
                        events.put(("message", box_warning))
                        box_warning_sent = True
                    backdrop.deiconify()
                    backdrop.lift()
                except PlatformError as error:
                    overlay_error = error
                    ui_root.quit()
                    return False
                window.deiconify()
                window.lift()
                visible = True
            window.lift()
            window.focus_force()
            entry.focus_set()
            return True

        def toggle() -> None:
            if visible:
                hide()
            else:
                reveal()

        def show_output() -> bool:
            nonlocal output_visible, overlay_error
            if not output_visible:
                if not panel_mode:
                    output_frame.pack(
                        fill="both", expand=True, padx=12, pady=(0, 10)
                    )
                output_visible = True
            if visible:
                try:
                    position(_OUTPUT_HEIGHT)
                except PlatformError as error:
                    overlay_error = error
                    ui_root.quit()
                    return False
            if panel_mode:
                render_panel()
            return True

        def append_output(message: str) -> None:
            nonlocal panel_scroll_offset
            if not show_output():
                return
            previous = output.get("1.0", "end-1c").rstrip("\n")
            output.configure(state="normal")
            output.mark_set("result_start", "end-1c")
            output.mark_gravity("result_start", "left")
            output.insert("end", f"{message}\n")
            output.configure(state="disabled")
            window.update_idletasks()
            output.yview("result_start")
            window.update_idletasks()
            update_scroll_hint()
            entry.focus_set()
            if panel_mode:
                # Show the new result from its first line.
                panel_scroll_offset = (
                    len(wrap_panel_text(previous, _BOX_WIDTH - 56)) if previous else 0
                )
                render_panel()

        def settle_result(initial: Result) -> Result:
            with open_results_lock:
                is_open, already_hidden = open_results.pop(
                    id(initial), (False, False)
                )
            result = initial
            while result.ask is not None:
                question = _PendingQuestion(result.ask)
                events.put(("question", question))
                question.ready.wait()
                if question.cancelled:
                    result = Result.fail("Cancelled.")
                    continue
                answered = answer(result.ask, question.reply)
                if answered is None:
                    events.put(
                        (
                            "message",
                            f"I didn't catch that. Please say: {result.ask.hint}",
                        )
                    )
                    continue
                result = answered

            if is_open and result.ok:
                if not already_hidden:
                    events.put(("opened", None))
                return result
            if background_token is not None and not result.ok:
                windows_overlay.log_overlay_error(
                    "Overlay command returned an error", "CommandError"
                )
            if result.message:
                events.put(("message", result.message))
            if result.should_exit:
                events.put(("exit", None))
            return result

        def observe_result(intent: Intent, result: Result) -> None:
            if (
                intent.verb == "overlay"
                and result.ok
                and len(intent.args) == 2
                and intent.args[0].casefold() in {"theme", "box"}
            ):
                events.put(("appearance_changed", None))
                return
            if intent.verb != "open":
                return
            already_hidden = result.ok and result.ask is None
            with open_results_lock:
                open_results[id(result)] = (True, already_hidden)
            if already_hidden:
                events.put(("opened", None))

        def run_command(command: str) -> None:
            try:
                run_chain(
                    command,
                    settle_result,
                    on_result=observe_result,
                )
            except Exception as error:
                if background_token is not None:
                    windows_overlay.log_overlay_error(
                        "Overlay command failed", error
                    )
                events.put(("message", f"Couldn't run that command: {error}"))
            finally:
                events.put(("finished", None))

        def clear_output() -> None:
            # Back to just the command box.
            nonlocal output_visible, panel_scroll_offset, overlay_error
            output.configure(state="normal")
            output.delete("1.0", "end")
            output.configure(state="disabled")
            panel_scroll_offset = 0
            if not output_visible:
                return
            output_visible = False
            if not panel_mode:
                output_frame.pack_forget()
            try:
                position(_BOX_HEIGHT)
            except PlatformError as error:
                overlay_error = error
                ui_root.quit()
                return
            if panel_mode:
                render_panel()

        def submit(_event=None):
            nonlocal busy, pending_question, history_index
            if pending_question is not None:
                question = pending_question
                pending_question = None
                question.reply = entry.get()
                entry.delete(0, "end")
                if panel_mode:
                    render_panel()
                question.ready.set()
                return "break"
            if busy:
                return "break"
            command = entry.get()
            if not command.strip():
                return "break"
            history.append(command)
            history_index = len(history)
            entry.delete(0, "end")
            if panel_mode:
                render_panel()
            if command.strip().casefold() in {"clear", "cls"}:
                clear_output()
                return "break"
            busy = True
            worker = threading.Thread(
                target=run_command, args=(command,), name="shelly-overlay-command",
                daemon=True,
            )
            try:
                worker.start()
            except RuntimeError as error:
                busy = False
                append_output(f"Couldn't start the command: {error}")
            return "break"

        def browse_history(direction: int):
            nonlocal history_index
            if busy or pending_question is not None or not history:
                return "break"
            history_index = max(0, min(len(history), history_index + direction))
            entry.delete(0, "end")
            if history_index < len(history):
                entry.insert("end", history[history_index])
            entry.icursor("end")
            if panel_mode:
                render_panel()
            return "break"

        def scroll_output(amount: int, unit: str):
            if panel_mode:
                return scroll_panel(
                    amount * (
                        max(1, (_OUTPUT_HEIGHT - 106) // 18)
                        if unit == "pages"
                        else 1
                    )
                )
            output.yview_scroll(amount, unit)
            return "break"

        def scroll_to(fraction: float):
            nonlocal panel_scroll_offset
            if panel_mode:
                lines = current_panel_output_lines()
                visible_lines = max(1, (_OUTPUT_HEIGHT - 106) // 18)
                panel_scroll_offset = round(
                    fraction * max(0, len(lines) - visible_lines)
                )
                render_panel()
                return "break"
            output.yview_moveto(fraction)
            return "break"

        def on_escape(_event):
            nonlocal pending_question
            if pending_question is not None:
                question = pending_question
                pending_question = None
                question.cancelled = True
                entry.delete(0, "end")
                if panel_mode:
                    render_panel()
                question.ready.set()
            else:
                hide()
            return "break"

        def handle_events() -> None:
            nonlocal pending_question, busy, closing, overlay_error
            if listener.error is not None:
                overlay_error = listener.error
                ui_root.quit()
                return
            stop_requested = getattr(listener, "stop_requested", None)
            if stop_requested is not None and stop_requested():
                closing = True
                if pending_question is not None:
                    pending_question.cancelled = True
                    pending_question.ready.set()
                    pending_question = None
            while True:
                try:
                    name, value = events.get_nowait()
                except queue.Empty:
                    break
                if name == "toggle":
                    toggle()
                elif name == "opened":
                    hide()
                elif name == "appearance_changed":
                    hide()
                    ui_root.update_idletasks()
                    reveal()
                elif name == "message":
                    if isinstance(value, str):
                        append_output(value)
                    else:
                        overlay_error = PlatformError(
                            "The overlay received an invalid result message."
                        )
                elif name == "question":
                    if not isinstance(value, _PendingQuestion):
                        overlay_error = PlatformError(
                            "The overlay received an invalid question."
                        )
                        ui_root.quit()
                        return
                    question = value
                    if not reveal():
                        question.cancelled = True
                        question.ready.set()
                        break
                    pending_question = question
                    append_output(f"{question.ask.prompt}\n{question.ask.hint}")
                elif name == "finished":
                    busy = False
                    pending_question = None
                    if closing:
                        ui_root.quit()
                elif name == "exit":
                    closing = True
                if overlay_error is not None:
                    ui_root.quit()
                    return
            if not closing or busy:
                ui_root.after(_POLL_INTERVAL_MS, poll_events)
            elif not busy:
                ui_root.quit()

        def poll_events() -> None:
            # A drawing error must never end the loop: it also serves the
            # hotkey and `overlay stop`.
            try:
                handle_events()
            except Exception as error:
                if background_token is None:
                    print(f"Overlay error: {error}")
                else:
                    windows_overlay.log_overlay_error("Overlay UI callback failed", error)
                try:
                    hide()
                finally:
                    ui_root.after(_POLL_INTERVAL_MS, poll_events)

        entry.bind("<Return>", submit)
        entry.bind("<KeyRelease>", refresh_panel_input, add="+")
        entry.bind("<<Paste>>", refresh_panel_input, add="+")
        entry.bind("<<Cut>>", refresh_panel_input, add="+")
        entry.bind("<<Clear>>", refresh_panel_input, add="+")
        entry.bind("<Up>", lambda _event: browse_history(-1))
        entry.bind("<Down>", lambda _event: browse_history(1))
        entry.bind("<Prior>", lambda _event: scroll_output(-1, "pages"))
        entry.bind("<Next>", lambda _event: scroll_output(1, "pages"))
        entry.bind("<Control-Up>", lambda _event: scroll_output(-3, "units"))
        entry.bind("<Control-Down>", lambda _event: scroll_output(3, "units"))
        entry.bind("<Control-Home>", lambda _event: scroll_to(0.0))
        entry.bind("<Control-End>", lambda _event: scroll_to(1.0))
        backdrop.bind("<Button-1>", on_backdrop_click)
        window.bind("<FocusOut>", on_focus_out)
        window.bind("<Escape>", on_escape)
        window.protocol("WM_DELETE_WINDOW", hide)
        if background_token is not None:
            windows_overlay._write_start_status(background_token, True)
            background_ready = True
        ui_root.after(_POLL_INTERVAL_MS, poll_events)
        ui_root.mainloop()
        if overlay_error is not None:
            raise overlay_error
    except PlatformError as error:
        report_error(str(error), error)
        exit_code = 1
    except ImportError as error:
        report_error(f"Couldn't load the overlay UI: {error}", error)
        exit_code = 1
    except KeyboardInterrupt:
        if background_token is None:
            print()
        else:
            windows_overlay.log_overlay_error("Background overlay interrupted", "KeyboardInterrupt")
    except Exception as error:
        tcl_error = getattr(tk, "TclError", None) if tk is not None else None
        if tcl_error is None or not isinstance(error, tcl_error):
            if background_token is None:
                raise
            report_error("Couldn't run the Shelly overlay.", error)
            exit_code = 1
        else:
            report_error(f"Couldn't run the Shelly overlay: {error}", error)
            exit_code = 1
    finally:
        try:
            if hotkey is not None:
                try:
                    hotkey.stop()
                except PlatformError as error:
                    if background_token is None:
                        print(error)
                    else:
                        windows_overlay.log_overlay_error(
                            "Couldn't stop the overlay hotkey listener", error
                        )
                    exit_code = 1
                if hotkey.error is not None and exit_code == 0:
                    if background_token is None:
                        print(hotkey.error)
                    else:
                        windows_overlay.log_overlay_error(
                            "Overlay hotkey listener failed", hotkey.error
                        )
                    exit_code = 1
        finally:
            if root is not None:
                root.destroy()

    return exit_code