"""Windows global-hotkey command box."""

import importlib
import queue
import threading
from dataclasses import dataclass, field
from types import ModuleType

from .. import platform
from ..core.engine import answer, run_chain
from ..core.intent import Intent
from ..core.result import Ask, Result
from ..platform.base import Platform, PlatformError

_BOX_WIDTH = 600
_BOX_HEIGHT = 112
_OUTPUT_HEIGHT = 340
_CARD_PADDING = 24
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
            font=("Segoe UI", 15),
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
            font=("Segoe UI", 10),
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

        def hide() -> None:
            nonlocal visible, backdrop_image, active_work_area
            window.withdraw()
            backdrop.withdraw()
            backdrop_label.configure(image="")
            backdrop_image = None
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
            nonlocal visible, overlay_error, backdrop_image
            nonlocal imaging_warning_sent, image_modules
            if not visible:
                try:
                    theme = windows_overlay.get_overlay_theme()
                    apply_theme(theme)
                    pointer_x, pointer_y = (
                        ui_root.winfo_pointerx(),
                        ui_root.winfo_pointery(),
                    )
                    bounds = system.overlay_monitor_bounds(pointer_x, pointer_y)
                    work_area = system.overlay_work_area(pointer_x, pointer_y)
                    position(
                        _OUTPUT_HEIGHT if output_visible else _BOX_HEIGHT,
                        work_area,
                    )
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
                    if theme in {"frosted", "mist"}:
                        if image_modules is None:
                            image_modules = windows_overlay.load_overlay_imaging()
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
            return True

        def append_output(message: str) -> None:
            if not show_output():
                return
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
                and intent.args[0].casefold() == "theme"
            ):
                events.put(("theme_changed", None))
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

        def submit(_event=None):
            nonlocal busy, pending_question, history_index
            if pending_question is not None:
                question = pending_question
                pending_question = None
                question.reply = entry.get()
                entry.delete(0, "end")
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
            return "break"

        def scroll_output(amount: int, unit: str):
            output.yview_scroll(amount, unit)
            return "break"

        def scroll_to(fraction: float):
            output.yview_moveto(fraction)
            return "break"

        def on_escape(_event):
            nonlocal pending_question
            if pending_question is not None:
                question = pending_question
                pending_question = None
                question.cancelled = True
                entry.delete(0, "end")
                question.ready.set()
            else:
                hide()
            return "break"

        def poll_events() -> None:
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
                elif name == "theme_changed":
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

        entry.bind("<Return>", submit)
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
