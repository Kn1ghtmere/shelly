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

_BOX_WIDTH = 440
_BOX_HEIGHT = 56
_OUTPUT_HEIGHT = 220
_POLL_INTERVAL_MS = 20


@dataclass
class _PendingQuestion:
    ask: Ask
    reply: str = ""
    cancelled: bool = False
    ready: threading.Event = field(default_factory=threading.Event)


_OverlayPayload = _PendingQuestion | str | None


def _geometry(width: int, height: int, x: int, y: int) -> str:
    x_offset = f"+{x}" if x >= 0 else str(x)
    y_offset = f"+{y}" if y >= 0 else str(y)
    return f"{width}x{height}{x_offset}{y_offset}"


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
        hotkey = system.create_overlay_hotkey(lambda: events.put(("toggle", None)))
        hotkey.start()
        if hotkey.error is not None:
            raise hotkey.error
        listener = hotkey
        tk = tkinter_module or importlib.import_module("tkinter")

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
        window.title("Shelly")
        window.attributes("-topmost", True)
        entry = tk.Entry(window)
        entry.pack(fill="both", expand=True, padx=12, pady=10)

        output_frame = tk.Frame(window)
        hint = tk.Label(output_frame, text="", anchor="e")
        output = tk.Text(output_frame, wrap="word", height=6, state="disabled")
        scrollbar = tk.Scrollbar(
            output_frame, orient="vertical", command=output.yview
        )
        hint.pack(side="bottom", fill="x")
        output.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        visible = False
        output_visible = False
        busy = False
        closing = False
        pending_question: _PendingQuestion | None = None
        history: list[str] = []
        history_index = 0
        overlay_error: PlatformError | None = None
        open_results: dict[int, tuple[bool, bool]] = {}
        open_results_lock = threading.Lock()

        def update_scroll_hint(_first=None, last=None) -> None:
            if last is None:
                _first, last = output.yview()
            hint.configure(text="PgDn for more" if float(last) < 1.0 else "")

        def output_scrolled(first, last) -> None:
            scrollbar.set(first, last)
            update_scroll_hint(first, last)

        output.configure(yscrollcommand=output_scrolled)

        def position(height: int) -> None:
            left, top, right, bottom = system.overlay_work_area(
                ui_root.winfo_pointerx(), ui_root.winfo_pointery()
            )
            x = left + (right - left - _BOX_WIDTH) // 2
            y = top + (bottom - top - height) // 2
            window.geometry(_geometry(_BOX_WIDTH, height, x, y))

        def hide() -> None:
            nonlocal visible
            window.withdraw()
            visible = False

        def reveal() -> bool:
            nonlocal visible, overlay_error
            if not visible:
                try:
                    position(_OUTPUT_HEIGHT if output_visible else _BOX_HEIGHT)
                except PlatformError as error:
                    overlay_error = error
                    ui_root.quit()
                    return False
                window.deiconify()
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
