"""HelloChusquis TUI v3 — widget-per-message, auto-scroll, live streaming."""
from __future__ import annotations

import time
from typing import Optional

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import (
    Button,
    Collapsible,
    Input,
    Markdown,
    Select,
    Static,
    TextArea,
)

from rich.spinner import Spinner as RichSpinner
from rich.text import Text

from tools.browser import browser_control_prompt

# ─── Palette ───
AMBER = "#f5a623"
GREEN = "#5eb97e"
BLUE = "#7eb8d4"
RED = "#e85d5d"
DIM = "#7e7a70"
MUTED = "#a09a8e"
SURFACE = "#0c0c0a"
BG = "#050504"
BORDER = "#1e1d1a"


# ─── CSS ───
TUI_CSS = """
Screen {
    background: #090a0c;
}

#top-bar {
    height: 1;
    background: #111318;
    dock: top;
    padding: 0 1;
    color: #b0b3ba;
}

#messages {
    height: 1fr;
    background: #090a0c;
    padding: 1 2 1 2;
    overflow-y: auto;
    scrollbar-size: 0 0;
}

MessageActions {
    height: auto;
    padding-left: 2;
}

MessageActions .msg-action {
    min-width: 3;
    width: 3;
    height: 1;
    padding: 0;
    background: transparent;
    border: none;
    color: #8a8f9a;
}

MessageActions .msg-action:hover {
    color: #f5a623;
}

#bottom {
    height: auto;
    dock: bottom;
}

#input-area {
    height: 4;
    background: #111318;
    border-top: tall #2a2d34;
    padding: 0 1;
}

#input-area.slash-open {
    height: auto;
}

#slash-menu {
    display: none;
    height: auto;
    max-height: 9;
    overflow-y: auto;
    background: #111318;
    border-top: tall #f5a623;
    padding: 0 1;
}

#input-area.slash-open #slash-menu {
    display: block;
}

.slash-row {
    height: 1;
    color: #cfc9bc;
}

.slash-row.selected {
    background: #f5a623;
    color: #121316;
}

#input-area ChatInput {
    background: #111318;
    border: none;
    color: #e8e3d8;
    height: 3;
}

#main {
    height: 1fr;
}

#sidebar {
    width: 30;
    min-width: 28;
    background: #111318;
    border-left: tall #2a2d34;
    padding: 1 2;
    overflow-y: auto;
    scrollbar-size: 0 0;
}

#status-bar {
    height: 1;
    background: #111318;
    color: #b0b3ba;
    padding: 0 1;
}

#command-palette {
    layer: overlay;
    width: 70;
    max-width: 90%;
    height: auto;
    max-height: 36;
    background: #15171c;
    border: tall #f5a623;
    padding: 1 2;
    display: none;
    margin-top: 4;
}

#command-palette.visible {
    display: block;
}

#model-dialog {
    width: 70;
    max-width: 90%;
    height: auto;
    max-height: 80%;
    padding: 1 2;
    border: tall #f5a623;
    background: #15171c;
}

#model-dialog Select {
    margin: 1 0;
}

#model-actions {
    height: auto;
    align-horizontal: right;
}

#palette-input {
    background: #15171c;
    border: none;
    color: #e8e3d8;
    margin: 0 1;
}

#palette-list {
    background: #15171c;
    height: auto;
    max-height: 24;
    overflow-y: auto;
}

.palette-item {
    padding: 0 1;
    height: 1;
    color: #b0b3ba;
}

.palette-item.selected {
    background: #f5a623;
    color: #050504;
}

.palette-item-description {
    color: #7e7a70;
    padding-left: 2;
    height: 1;
}
"""


class TopBar(Widget):
    """Session info bar."""
    CSS = """
    TopBar {
        height: 1;
        dock: top;
        background: #0c0c0a;
        color: #a09a8e;
        padding: 0 1;
    }
    """
    _elapsed = reactive("0s")
    _msgs = reactive(0)
    _tools = reactive(0)
    _provider = reactive("")
    _processing = reactive(False)

    def render(self) -> Text:
        t = Text()
        t.append(" ⌬ ", style=f"bold {AMBER}")
        t.append("HelloChusquis", style="bold")
        if self._processing:
            t.append("  ·  Working…", style=f"bold {AMBER}")
        elif self._elapsed:
            t.append(f"  ·  {self._elapsed}", style="dim")
        if self._provider:
            t.append(f"  ·  {self._provider}", style=f"bold {GREEN}")
        return t


class StatusBar(Widget):
    """Bottom status bar."""
    CSS = """
    StatusBar {
        height: 1;
        background: #0c0c0a;
        color: #7e7a70;
        padding: 0 1;
    }
    """

    def render(self) -> Text:
        t = Text()
        t.append("Ctrl+P", style=f"bold {AMBER}")
        t.append(" commands   ", style="dim")
        t.append("F2/Ctrl+M", style=f"bold {AMBER}")
        t.append(" model   ", style="dim")
        t.append("Ctrl+L", style=f"bold {AMBER}")
        t.append(" clear   ", style="dim")
        t.append("Ctrl+X", style=f"bold {AMBER}")
        t.append(" cancel", style="dim")
        return t


class SideBar(Widget):
    """Right info rail: session stats on top, live plan below."""
    _provider = reactive("–")
    _model = reactive("–")
    _msgs = reactive(0)
    _tokens = reactive("–")
    _tools = reactive(0)
    _plan_task = reactive("")
    _plan_steps = reactive(tuple())
    _plan_done = reactive(tuple())  # booleans per step

    def render(self) -> Text:
        t = Text()
        t.append(" session\n", style=f"bold {AMBER}")
        t.append(" ───────────────\n", style="dim")
        t.append(" provider  ", style="dim")
        t.append(f"{self._provider}\n", style=f"bold {GREEN}")
        t.append(" model     ", style="dim")
        t.append(f"{self._model}\n")
        t.append(" msgs      ", style="dim")
        t.append(f"{self._msgs}\n", style="bold")
        t.append(" tokens    ", style="dim")
        t.append(f"{self._tokens}\n", style="bold")
        t.append(" tools     ", style="dim")
        t.append(f"{self._tools}\n", style="bold")
        t.append("\n plan\n", style=f"bold {AMBER}")
        t.append(" ───────────────\n", style="dim")
        if not self._plan_steps:
            t.append(" No plan yet.\n", style="dim")
            t.append(" /plan <task>\n", style="dim")
        else:
            t.append(f" {self._plan_task[:28]}\n", style=f"bold {AMBER}")
            for i, step in enumerate(self._plan_steps):
                mark = "✓" if i < len(self._plan_done) and self._plan_done[i] else "·"
                style = GREEN if mark == "✓" else "dim"
                t.append(f" {mark} {i + 1}. {step[:28]}\n", style=style)
        return t

    def set_plan(self, task: str, steps: list[str]) -> None:
        self._plan_task = task or ""
        self._plan_steps = tuple(steps or [])
        self._plan_done = tuple()

    def mark_step(self, index: int) -> None:
        done = list(self._plan_done)
        while len(done) <= index:
            done.append(False)
        done[index] = True
        self._plan_done = tuple(done)


class CommandPalette(Widget):
    """Command palette overlay: real Input + filtered list."""
    CSS = """
    CommandPalette {
        layer: overlay;
        width: 78;
        height: auto;
        max-height: 36;
        background: #0c0c0a;
        border: tall #f5a623;
        padding: 1 2;
        display: none;
        margin-top: 4;
    }
    CommandPalette.visible {
        display: block;
    }
    """
    _visible = reactive(False)
    _selected = reactive(0)
    _commands = reactive(list[tuple[str, str, str]]())  # (id, title, desc)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._commands = [
            ("model", "Choose Model", "Select the provider and model for this session"),
            ("status", "Provider Status", "Show provider status and latency"),
            ("clear", "Clear History", "Clear conversation history"),
            ("help", "Show Help", "Display available commands"),
            ("capabilities", "Capabilities", "List tools, skills and plugins"),
            ("web", "Web UI", "Launch web interface on localhost:8000"),
            ("config", "Config", "Open configuration wizard"),
            ("plan", "Plan Task", "Generate execution plan for complex task"),
            ("feedback+", "Positive Feedback", "Mark last response as helpful"),
            ("feedback-", "Negative Feedback", "Mark last response as unhelpful"),
        ]
        self._filtered = list(self._commands)

    def compose(self) -> ComposeResult:
        yield Input(placeholder="Type to filter commands...", id="palette-input")
        yield Static(id="palette-list")

    def render(self) -> Text:
        return Text()

    def _refresh_list(self) -> None:
        lst = self.query_one("#palette-list", Static)
        t = Text()
        for i, (cmd_id, title, desc) in enumerate(self._filtered):
            if i == self._selected:
                t.append(f" ▸ {title}\n", style=f"bold {AMBER}")
                t.append(f"   {desc}\n", style="dim")
            else:
                t.append(f"   {title}\n", style="dim")
        if not self._filtered:
            t.append(" No matching commands.\n", style="dim")
        t.append("\n ", style="dim")
        t.append("↑↓ navigate  ·  enter select  ·  esc close", style="dim")
        lst.update(t)

    def on_mount(self) -> None:
        self._refresh_list()

    def on_input_changed(self, event: Input.Changed) -> None:
        query = event.value.lower()
        self._filtered = [
            (cid, title, desc)
            for cid, title, desc in self._commands
            if query in title.lower() or query in desc.lower()
        ]
        self._selected = 0
        self._refresh_list()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        # Input consumes Enter; app.on_key never sees it.
        app = self.app
        cmd_id = self.get_selected()
        if cmd_id:
            app._execute_palette_command(cmd_id)

    def toggle(self):
        self._visible = not self._visible
        if self._visible:
            self._selected = 0
            self._filtered = list(self._commands)
            self._refresh_list()
            self.add_class("visible")
            self.query_one("#palette-input", Input).focus()
        else:
            self.remove_class("visible")

    def move_up(self):
        if self._selected > 0:
            self._selected -= 1
            self._refresh_list()

    def move_down(self):
        if self._selected < len(self._filtered) - 1:
            self._selected += 1
            self._refresh_list()

    def get_selected(self) -> Optional[str]:
        if self._visible and self._filtered:
            return self._filtered[self._selected][0]
        return None


def _models_for_provider(provider: dict) -> list[str]:
    models = [provider.get("model", "")]
    try:
        from core.setup import KNOWN_PROVIDERS
        catalog_entry = next(
            (
                item for item in KNOWN_PROVIDERS
                if item.get("base_url", "").rstrip("/") == str(provider.get("base_url") or "").rstrip("/")
            ),
            None,
        )
        if catalog_entry:
            models.extend(catalog_entry.get("models", []))
    except ImportError:
        pass
    return list(dict.fromkeys(model for model in models if model))


def _model_choices(providers: list[dict]) -> list[tuple[str, str, str]]:
    choices = []
    for provider in providers:
        name = provider.get("name", "")
        for model in _models_for_provider(provider):
            choices.append((f"{name}  ·  {model}", name, model))
    return choices


class ModelPicker(ModalScreen[tuple[str, str] | None]):
    """Focused chooser for the provider and model used by TUI requests."""

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    CSS = """
    ModelPicker {
        align: center middle;
        background: $background 80%;
    }

    #model-dialog {
        width: 70;
        max-width: 90%;
        height: auto;
        max-height: 80%;
        padding: 1 2;
        border: tall #f5a623;
        background: #15171c;
    }

    #model-choice {
        margin: 1 0;
        max-height: 18;
    }

    #model-actions {
        height: auto;
        align-horizontal: right;
    }
    """

    def __init__(self, choices: list[tuple[str, str, str]], selected_provider: str, selected_model: str):
        super().__init__()
        self.choices = choices
        self.selected = next(
            (
                str(index)
                for index, (_, provider, model) in enumerate(choices)
                if provider == selected_provider and model == selected_model
            ),
            "0",
        )

    def compose(self) -> ComposeResult:
        options = [(label, str(index)) for index, (label, _, _) in enumerate(self.choices)]
        with Vertical(id="model-dialog"):
            yield Static("Choose a model", classes="title")
            yield Static("This choice is used for chat and planned tasks.", classes="subtitle")
            yield Select(options, value=self.selected, allow_blank=False, id="model-choice")
            with Horizontal(id="model-actions"):
                yield Button("Cancel", id="cancel-model")
                yield Button("Use model", id="apply-model", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#model-choice", Select).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id != "apply-model":
            self.dismiss(None)
            return
        selected = self.query_one("#model-choice", Select).value
        if selected is None:
            self.dismiss(None)
            return
        try:
            _, provider, model = self.choices[int(selected)]
        except (ValueError, IndexError):
            self.dismiss(None)
            return
        self.dismiss((provider, model))

    def action_cancel(self) -> None:
        self.dismiss(None)


class CircularSpinner(Widget):
    """Small circular arc spinner shown next to the agent label while streaming."""

    DEFAULT_CSS = """
    CircularSpinner {
        width: 3;
        height: 1;
        color: #5eb97e;
    }
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._frames = RichSpinner("arc", text="").frames
        self._frame = 0
        self.set_interval(0.08, self.refresh)

    def render(self):
        self._frame += 1
        return Text(self._frames[self._frame % len(self._frames)],
                    style="bold #5eb97e")


class MessageLog(VerticalScroll):
    """Scrollable message area — one widget per message, auto-scrolls."""
    CSS = """
    MessageLog {
        height: 1fr;
        background: #050504;
        padding: 0 1;
        overflow-y: auto;
        scrollbar-size: 0 0;
    }
    """

    def add(self, widget: Widget) -> None:
        self.mount(widget)
        self.scroll_end(animate=False)


class ChatInput(TextArea):
    """Multiline chat box: wraps + scrolls, Enter sends, Shift+Enter newline."""
    # NOTE: Binding alone can't beat TextArea._on_key (it stop()s Enter),
    # so Enter is intercepted in _on_key below.

    def __init__(self, **kwargs):
        super().__init__(
            "",
            show_line_numbers=False,
            soft_wrap=True,
            placeholder="Type a message...  (Enter send · Shift+Enter newline · Ctrl+P commands)",
            **kwargs,
        )

    async def _on_key(self, event) -> None:
        app = self.app
        if getattr(app, "_slash_items", None):
            if event.key == "down":
                event.stop(); event.prevent_default(); app._slash_move(1); return
            if event.key == "up":
                event.stop(); event.prevent_default(); app._slash_move(-1); return
            if event.key == "enter":
                event.stop(); event.prevent_default(); app._slash_select(); return
            if event.key == "escape":
                event.stop(); event.prevent_default(); app._hide_slash(); return
        if event.key == "escape":
            event.stop()
            event.prevent_default()
            self.app.action_cancel()
            return
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            submit = getattr(self.app, "submit_chat_text", None)
            if callable(submit):
                submit(self.text)
            return
        if event.key == "shift+enter":
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        await super()._on_key(event)

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        # Typing "/" opens a filtered list of every tool, skill and plugin.
        render = getattr(self.app, "_render_slash", None)
        if callable(render):
            render(self.text)


class MessageActions(Horizontal):
    """Icon-only actions shown under every agent reply."""

    def __init__(self, text: str, **kwargs):
        super().__init__(**kwargs)
        self._text = text

    def compose(self) -> ComposeResult:
        yield Button("⧉", id="copy", classes="msg-action", tooltip="Copiar")
        yield Button("👍", id="like", classes="msg-action", tooltip="Feedback positivo")
        yield Button("👎", id="dislike", classes="msg-action", tooltip="Feedback negativo")
        yield Button("↩", id="reply", classes="msg-action", tooltip="Responder")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        app = self.app
        action = event.button.id
        if action == "copy":
            try:
                import subprocess
                subprocess.run(["pbcopy"], input=self._text, text=True, check=True)
                app._add_system_msg("Copiado al portapapeles")
            except Exception:
                app._add_system_msg("No se pudo copiar")
        elif action == "like":
            app._add_system_msg("👍 Feedback positivo registrado")
        elif action == "dislike":
            app._add_system_msg("👎 Feedback negativo registrado")
        elif action == "reply":
            box = app.query_one("#input", ChatInput)
            quote = "\n".join("> " + line for line in self._text[:300].splitlines())
            box.insert(quote + "\n\n")
            box.focus()


class InputArea(Widget):
    """Bottom input area — bigger box."""
    CSS = """
    InputArea {
        height: 4;
        background: #0c0c0a;
        border-top: tall #1e1d1a;
        padding: 0 1;
    }
    """

    def compose(self) -> ComposeResult:
        yield Static(id="slash-menu", classes="slash-menu")
        yield ChatInput(id="input")


class HelloChusquisTUI(App):
    """Full-screen TUI app."""
    CSS = TUI_CSS
    TITLE = "HelloChusquis"

    BINDINGS = [
        Binding("ctrl+c", "quit", "Quit", show=True),
        Binding("ctrl+x", "cancel", "Cancel", show=True),
        Binding("ctrl+l", "clear", "Clear", show=True),
        Binding("ctrl+s", "status", "Status", show=True),
        Binding("f2", "select_model", "Model", show=True),
        Binding("ctrl+m", "select_model", "Model", show=True),
        Binding("ctrl+p", "command_palette", "Commands", show=True),
        Binding("ctrl+k", "command_palette", "Commands", show=False),
    ]

    def __init__(self, agent=None, config=None):
        # Light driver: avoids Textual's 100% CPU spin when stdin is EOF/piped
        # (launchers, `open`, background jobs). Passed directly because
        # TEXTUAL_DRIVER env is read at textual.constants import time.
        from ui.light_driver import LightInputDriver
        super().__init__(driver_class=LightInputDriver)
        self.agent = agent
        self.config = config
        self._t0 = time.time()
        self._msg_count = 0
        self._tool_count = 0
        self._processing = False
        self._palette_open = False
        self._cancel_requested = False
        self._slash_items = []
        self._slash_index = 0
        self._web_proc = None
        self._web_port = None
        providers = self._configured_providers()
        initial = next(iter(sorted(providers, key=lambda item: item.get("priority", 0))), {})
        self._selected_provider = initial.get("name", "")
        self._selected_model = initial.get("model", "")

    def _configured_providers(self) -> list[dict]:
        configured = (self.config or {}).get("providers", [])
        if isinstance(configured, dict):
            configured = list(configured.values())
        return [provider for provider in configured if isinstance(provider, dict)]

    def compose(self) -> ComposeResult:
        yield TopBar(id="top-bar")
        yield CommandPalette(id="command-palette")
        with Horizontal(id="main"):
            yield MessageLog(id="messages")
            yield SideBar(id="sidebar")
        with Vertical(id="bottom"):
            yield InputArea(id="input-area")
            yield StatusBar(id="status-bar")

    def on_mount(self) -> None:
        self.query_one("#input").focus()
        self._set_sidebar_visibility(self.size.width)
        self._update_topbar()
        self._add_system_msg("Ask anything. Ctrl+P opens commands; F2 or Ctrl+M changes your model.")

    def on_resize(self, event) -> None:
        self._set_sidebar_visibility(event.size.width)

    def _set_sidebar_visibility(self, width: int) -> None:
        sidebar = self.query_one("#sidebar", SideBar)
        sidebar.display = width >= 112

    def _update_topbar(self):
        bar = self.query_one("#top-bar")
        elapsed = int(time.time() - self._t0)
        m, s = divmod(elapsed, 60)
        bar._elapsed = f"{m}m{s}s" if m else f"{s}s"
        bar._msgs = self._msg_count
        bar._tools = self._tool_count
        bar._processing = self._processing
        provider, model, tokens = "", "", "–"
        if self.agent:
            try:
                statuses = self.agent.pool.status()
                active = next((s for s in statuses if s["status"] == "ready"), None) or (statuses[0] if statuses else None)
                if active:
                    provider, model = active["name"], active["model"]
                    bar._provider = f"{provider} · {model}"
            except Exception:
                pass
            try:
                n = self.agent.history.get_token_count(self.agent.history.messages)
                tokens = f"{n / 1000:.1f}k" if n >= 1000 else str(n)
            except Exception:
                pass
        if self._selected_provider and self._selected_model:
            provider = self._selected_provider
            model = self._selected_model
            bar._provider = f"{provider} · {model}"
        try:
            side = self.query_one("#sidebar", SideBar)
            side._provider = provider or "–"
            side._model = model or "–"
            side._msgs = self._msg_count
            side._tokens = tokens
            side._tools = self._tool_count
        except Exception:
            pass

    # ─── Message widgets ───
    def _label(self, name: str, color: str) -> Text:
        t = Text()
        t.append(" │ ", style=f"bold {color}")
        t.append(f"{name}\n", style=f"bold {color}")
        return t

    def _add_user_msg(self, text: str):
        self.query_one("#messages", MessageLog).add(
            Static(self._label("you", AMBER) + Text(text)))
        self._msg_count += 1
        self._update_topbar()

    def _add_agent_msg(self, text: str):
        log = self.query_one("#messages", MessageLog)
        log.add(Static(self._label("agent", GREEN) + Text(text)))
        log.add(MessageActions(text))
        self._msg_count += 1
        self._update_topbar()

    def _add_agent_md(self, text: str):
        log = self.query_one("#messages", MessageLog)
        log.add(Static(self._label("agent", GREEN)))
        log.add(Markdown(text))
        log.add(MessageActions(text))
        self._msg_count += 1
        self._update_topbar()

    def _add_tool_msg(self, tool: str, params: str):
        t = Text()
        t.append(" │ ", style="dim")
        t.append(f"{tool} ", style=f"bold {BLUE}")
        t.append(params, style="dim")
        self.query_one("#messages", MessageLog).add(Static(t))
        self._tool_count += 1
        self._update_topbar()

    def _add_tool_result(self, tool: str, success: bool, output: str):
        t = Text()
        t.append(" │ ", style="dim")
        t.append(f" {'✓' if success else '✗'} ", style=GREEN if success else RED)
        truncated = output.strip()[:400]
        if len(output.strip()) > 400:
            truncated += "..."
        t.append(truncated, style="dim")
        self.query_one("#messages", MessageLog).add(Static(t))

    def _add_system_msg(self, text: str):
        self.query_one("#messages", MessageLog).add(
            Static(Text(f" {text}", style="dim")))

    def _add_error(self, text: str):
        t = Text()
        t.append(" │ ", style=f"bold {RED}")
        t.append("error ", style=f"bold {RED}")
        t.append(text, style=RED)
        self.query_one("#messages", MessageLog).add(Static(t))

    def _add_help(self):
        t = Text()
        t.append(" Commands\n", style=f"bold {AMBER}")
        t.append(" │ /help      Show this help\n", style="dim")
        t.append(" │ /          List tools, skills and plugins\n", style="dim")
        t.append(" │ /web       Start web UI and open browser\n", style="dim")
        t.append(" │ /status    Provider status\n", style="dim")
        t.append(" │ /clear     Clear history\n", style="dim")
        t.append(" │ /plan      Force plan: /plan <task>\n", style="dim")
        t.append(" │ /browser-control  Force real browser: /browser-control <task>\n", style="dim")
        t.append(" │ remember … Save a fact: remember my editor is vim\n", style="dim")
        t.append(" │ forget …   Drop memories matching a key\n", style="dim")
        t.append(" │ exit       Exit\n", style="dim")
        self.query_one("#messages", MessageLog).add(Static(t))

    def _add_capabilities(self):
        """`/`: show everything the agent can call, so nothing stays hidden."""
        if not self.agent:
            self._add_error("No agent configured.")
            return
        tools = [t.get("function", {}) for t in getattr(self.agent, "tools_schema", [])]
        skills = [s["name"] for s in self.agent.skills.list_skills()]
        plugins = [p.get("name", "?") for p in getattr(self.agent, "plugins", [])]
        t = Text()
        t.append(" Toolbox\n", style=f"bold {AMBER}")
        t.append(f" │ Tools ({len(tools)}): {', '.join(x.get('name','?') for x in tools)}\n", style="dim")
        t.append(f" │ Skills ({len(skills)}): {', '.join(skills) or 'none'}\n", style="dim")
        t.append(f" │ Plugins ({len(plugins)}): {', '.join(plugins) or 'none'}\n", style="dim")
        t.append(" │ Usa `skill show <name>` para leer una skill.\n", style="dim")
        self.query_one("#messages", MessageLog).add(Static(t))

    def _slash_catalog(self):
        """All tools, skills and plugins as (label, insertion) pairs."""
        items = []
        if self.agent:
            for tool in getattr(self.agent, "tools_schema", []):
                name = tool.get("function", {}).get("name", "?")
                items.append((f"⚙ {name}  tool", name + " "))
            for s in self.agent.skills.list_skills():
                name = s["name"]
                items.append((f"★ {name}  skill",
                              "/browser-control " if name == "browser-control"
                              else f"skill show {name} "))
            for p in getattr(self.agent, "plugins", []):
                name = p.get("name", "?")
                items.append((f"◈ {name}  plugin", name + " "))
        return items

    def _render_slash(self, text: str):
        menu = self.query_one("#slash-menu", Static)
        area = self.query_one(InputArea)
        if (not text.startswith("/") or " " in text or not self.agent):
            area.remove_class("slash-open")
            self._slash_items = []
            return
        q = text[1:].lower()
        matches = [(label, ins) for label, ins in self._slash_catalog()
                   if q in label.lower()]
        matches.sort(key=lambda x: not x[0].lower().split(" ", 1)[1].startswith(q))
        self._slash_items = matches[:9]  # shortcut: 9 rows max; paginate if catalogs grow
        self._slash_index = 0
        t = Text()
        for i, (label, _) in enumerate(self._slash_items):
            t.append(("▸ " if i == 0 else "  ") + label + "\n",
                     style=f"bold {AMBER}" if i == 0 else "dim")
        menu.update(t)
        area.add_class("slash-open")

    def _hide_slash(self):
        self.query_one(InputArea).remove_class("slash-open")
        self._slash_items = []

    def _slash_move(self, delta: int):
        if not self._slash_items:
            return
        self._slash_index = max(0, min(len(self._slash_items) - 1,
                                       self._slash_index + delta))
        menu = self.query_one("#slash-menu", Static)
        t = Text()
        for i, (label, _) in enumerate(self._slash_items):
            t.append(("▸ " if i == self._slash_index else "  ") + label + "\n",
                     style=f"bold {AMBER}" if i == self._slash_index else "dim")
        menu.update(t)
        log = self.query_one("#messages", MessageLog)
        log.scroll_end(animate=False)

    def _slash_select(self):
        if not self._slash_items:
            return
        insertion = self._slash_items[self._slash_index][1]
        self._hide_slash()
        box = self.query_one("#input", ChatInput)
        box.clear()
        box.insert(insertion)
        box.focus()

    def start_web(self):
        """Launch the real web UI (`cli.py web`) and open it in a browser."""
        if self._web_proc and self._web_proc.poll() is None:
            self._add_system_msg(f"Web ya activa: http://127.0.0.1:{self._web_port}")
            return
        import socket
        import subprocess
        import sys
        from pathlib import Path
        from cli import _open_browser, pick_free_port

        root = Path(__file__).resolve().parents[1]
        port = 7272
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind(("127.0.0.1", port))
            probe.close()
        except OSError:
            probe.close()
            port = pick_free_port("127.0.0.1")
        self._web_port = port
        self._web_proc = subprocess.Popen(
            [sys.executable, str(root / "cli.py"), "web", "--no-browser",
             "--port", str(port)],
            cwd=str(root), stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
        )
        # Give uvicorn a second to bind before pointing the browser at it.
        time.sleep(1)
        _open_browser("127.0.0.1", port)
        self._add_system_msg(f"Web iniciada: http://127.0.0.1:{port}")

    def _add_status(self):
        if not self.agent:
            self._add_error("No agent configured.")
            return
        t = Text()
        t.append(" Provider Status\n", style=f"bold {AMBER}")
        try:
            try:
                statuses = self.agent.pool.status(live=True)
            except TypeError:
                statuses = self.agent.pool.status()
            for p in statuses:
                color = GREEN if p["status"] == "ready" else RED
                t.append(" │ ● ", style=color)
                t.append(f"{p['name']}", style="bold")
                t.append(f" — {p['model']}", style="dim")
                if p.get("avg_ms"):
                    t.append(f"  {p['avg_ms']}ms · {p.get('calls', 0)} calls", style="dim")
                t.append("\n")
        except Exception as e:
            t.append(f" │ Error: {e}\n", style=RED)
        self.query_one("#messages", MessageLog).add(Static(t))

    def _add_plan(self, steps: list[str], task: str):
        try:
            self.query_one("#sidebar", SideBar).set_plan(task, steps)
        except Exception:
            pass
        t = Text()
        t.append(" │ plan ", style=f"bold {AMBER}")
        t.append(f"{task} → sidebar ({len(steps)} steps)", style="dim")
        self.query_one("#messages", MessageLog).add(Static(t))
        self._msg_count += 1
        self._update_topbar()

    def _mark_plan_step(self, index: int):
        try:
            self.query_one("#sidebar", SideBar).mark_step(index)
        except Exception:
            pass

    # ─── Command Palette ───
    def action_command_palette(self):
        palette = self.query_one("#command-palette")
        palette.toggle()
        self._palette_open = palette._visible
        if not self._palette_open:
            self.query_one("#input").focus()

    def _close_palette(self):
        palette = self.query_one("#command-palette")
        if palette._visible:
            palette.toggle()
        self._palette_open = False
        self.query_one("#input").disabled = False
        self.query_one("#input").focus()

    def _execute_palette_command(self, cmd_id: str):
        self._close_palette()

        if cmd_id == "status":
            self._add_status()
        elif cmd_id == "model":
            self.action_select_model()
        elif cmd_id == "clear":
            self.action_clear()
        elif cmd_id == "help":
            self._add_help()
        elif cmd_id == "capabilities":
            self._add_capabilities()
        elif cmd_id == "web":
            self.start_web()
        elif cmd_id == "config":
            self._open_config()
        elif cmd_id == "plan":
            self._add_system_msg("Type /plan <task> to generate a plan.")
        elif cmd_id == "feedback+":
            self._add_system_msg("👍 Feedback noted.")
        elif cmd_id == "feedback-":
            self._add_system_msg("👎 Feedback noted.")

    def action_select_model(self) -> None:
        providers = self._configured_providers()
        choices = _model_choices(providers)
        if not choices:
            self._add_error("No configured models are available. Run 'hellochusquis config' first.")
            return
        self.push_screen(
            ModelPicker(choices, self._selected_provider, self._selected_model),
            self._model_selected,
        )

    def _model_selected(self, selection: tuple[str, str] | None) -> None:
        if not selection:
            return
        provider_name, model = selection
        provider = next(
            (item for item in self._configured_providers() if item.get("name") == provider_name),
            None,
        )
        if provider is None:
            self._add_error("That provider is no longer configured.")
            return
        previous_model = provider.get("model", "")
        provider["model"] = model
        try:
            from core.setup import _save_config_securely
            _save_config_securely(self.config)
        except Exception as exc:
            provider["model"] = previous_model
            self._add_error(f"Could not save model selection: {exc}")
            return
        self._selected_provider = provider_name
        self._selected_model = model
        self._add_system_msg(f"Using {provider_name} · {model}.")
        self._update_topbar()

    def _open_config(self) -> None:
        if self._processing:
            self._add_system_msg("Finish the current task before opening setup.")
            return
        self._set_processing(True)
        self._add_system_msg("Opening local setup in your browser…")

        def edit_config():
            from web.setup import run_setup_frontend

            try:
                updated = run_setup_frontend(
                    on_url=lambda url: self.call_from_thread(
                        self._add_system_msg, f"Setup page: {url}"
                    )
                )
                self.call_from_thread(self._apply_config, updated)
            except Exception as exc:
                self.call_from_thread(self._config_failed, str(exc))

        import threading
        threading.Thread(target=edit_config, name="hc-config-setup", daemon=True).start()

    def _config_failed(self, error: str) -> None:
        self._add_error(f"Could not open browser setup: {error}")
        self._set_processing(False)

    def _apply_config(self, config: dict) -> None:
        try:
            from core.provider import ProviderPool
            self.agent.pool = ProviderPool(config=config)
            self.agent.config = config
            self.config = config
            providers = self._configured_providers()
            selected = next(iter(sorted(providers, key=lambda item: item.get("priority", 0))), {})
            self._selected_provider = selected.get("name", "")
            self._selected_model = selected.get("model", "")
            self._add_system_msg("Configuration saved and providers refreshed.")
        except Exception as exc:
            self._add_error(f"Configuration saved, but providers could not be refreshed: {exc}")
        finally:
            self._set_processing(False)

    # ─── Input Handling (Enter sends, Shift+Enter newline via ChatInput) ───
    def submit_chat_text(self, raw: str) -> None:
        text = (raw or "").strip()
        try:
            self.query_one("#input", ChatInput).clear()
        except Exception:
            pass

        if not text:
            return

        if self._processing:
            self._add_system_msg("Busy — wait or press Ctrl+X to cancel.")
            return

        self._add_user_msg(text)

        if text in ("exit", "quit"):
            self.action_quit()
            return

        if text == "/web":
            self.start_web()
            return

        if text == "/":
            self._add_capabilities()
            return

        if text == "/help":
            self._add_help()
            return

        if text == "/status":
            self._add_status()
            return

        if text == "/clear":
            if self.agent:
                self.agent.history.clear()
            self._add_system_msg("History cleared.")
            return

        if text.startswith("/browser-control"):
            task = text[len("/browser-control"):].strip()
            if not task:
                self._add_system_msg("Uso: /browser-control <tarea>")
                return
            self._run_message(browser_control_prompt(task))
            return

        if text.startswith("/plan "):
            task = text[6:].strip()
            self._run_plan(task)
            return

        self._run_message(text)

    def on_key(self, event) -> None:
        """Handle key events for palette navigation."""
        if self._palette_open:
            palette = self.query_one("#command-palette")
            if event.key == "up":
                palette.move_up()
                event.stop()
            elif event.key == "down":
                palette.move_down()
                event.stop()
            elif event.key == "escape":
                self._close_palette()
                event.stop()
        elif event.key == "escape":
            # Palette closed: Esc cancels the in-flight response.
            self.action_cancel()
            event.stop()

    # ─── Agent Execution ───
    @work(thread=True)
    def _run_message(self, text: str):
        if not self.agent:
            self.call_from_thread(self._add_error, "No agent configured.")
            return

        self.call_from_thread(self._set_processing, True)
        try:
            from main import is_complex
            if is_complex(text):
                self._run_plan_task(text)
                return
            # Streaming path: spinner → gray thinking box → live answer text.
            self.call_from_thread(self._start_stream_ui)
            full: list[str] = []
            think: list[str] = []
            last_flush = [time.time()]
            last_think_flush = [0.0]

            def flush(force=False):
                now = time.time()
                if force or now - last_flush[0] > 0.1:
                    last_flush[0] = now
                    self.call_from_thread(self._stream_set_text, "".join(full))

            for ev in self.agent.stream_run(
                text, provider=self._selected_provider or None,
                model=self._selected_model or None,
            ):
                if self._cancel_requested:
                    self._cancel_requested = False
                    self.call_from_thread(self._add_system_msg, "Cancelled.")
                    break
                etype = ev.get("type")
                if etype == "reasoning":
                    think.append(ev["content"])
                    # Throttle: one UI post per reasoning token floods the
                    # Textual thread (query+update+scroll each) and starves
                    # the answer. 3 refreshes/s is plenty for a collapsed box.
                    now = time.time()
                    if now - last_think_flush[0] > 0.3:
                        last_think_flush[0] = now
                        self.call_from_thread(self._stream_set_thinking, "".join(think))
                elif etype == "chunk":
                    full.append(ev["content"])
                    flush()
                elif etype == "tool_call":
                    flush(force=True)
                    self.call_from_thread(self._add_tool_msg,
                                          ev.get("tool", "?"), str(ev.get("args", {})))
                elif etype == "tool_result":
                    self.call_from_thread(self._add_tool_result,
                                          ev.get("tool", "?"),
                                          ev.get("success", False),
                                          ev.get("output", ""))
            flush(force=True)
            self.call_from_thread(self._finish_stream_ui, "".join(full))
        except RuntimeError as e:
            self.call_from_thread(self._stream_cleanup)
            self.call_from_thread(self._add_error, str(e))
        except Exception as e:
            self.call_from_thread(self._stream_cleanup)
            self.call_from_thread(self._add_error, f"Unexpected error: {e}")
        finally:
            self.call_from_thread(self._set_processing, False)

    def _run_plan_task(self, task: str):
        """Shared plan path: generate + execute with visible progress."""
        self.call_from_thread(self._add_agent_msg, "Complex task — generating plan...")
        from core.planner import generate_plan, execute_plan
        # Spinner row stays up through plan generation + execution:
        # this path has no streaming, so without it the UI looks dead.
        self.call_from_thread(self._start_stream_ui)
        steps = generate_plan(
            task, self.agent.pool,
            provider_name=self._selected_provider or None,
            model=self._selected_model or None,
        )
        if steps:
            self.call_from_thread(self._add_plan, steps, task)

            def notify(msg: str):
                # "Step N/M:" lines mark step completion in the sidebar.
                if msg.startswith("Step "):
                    try:
                        n = int(msg.split()[1].split("/")[0])
                        if n > 1:
                            self.call_from_thread(self._mark_plan_step, n - 2)
                    except Exception:
                        pass
                self.call_from_thread(self._add_agent_msg, msg)

            # notify → visible in TUI (execute_plan's stdout is invisible
            # here); quiet skips stdout prints that would corrupt the screen.
            execute_plan(
                steps, self.agent, notify=notify, quiet=True,
                provider_name=self._selected_provider or None,
                model=self._selected_model or None,
            )
            if steps:
                self.call_from_thread(self._mark_plan_step, len(steps) - 1)
        else:
            self.call_from_thread(self._add_error, "Could not generate plan.")
        self.call_from_thread(self._finish_stream_ui, "")

    @work(thread=True)
    def _run_plan(self, task: str):
        if not self.agent:
            self.call_from_thread(self._add_error, "No agent configured.")
            return

        self.call_from_thread(self._set_processing, True)
        try:
            self._run_plan_task(task)
        except Exception as e:
            self.call_from_thread(self._stream_cleanup)
            self.call_from_thread(self._add_error, f"Plan error: {e}")
        finally:
            self.call_from_thread(self._set_processing, False)

    # ─── Streaming UI helpers (run on UI thread via call_from_thread) ───
    def _start_stream_ui(self):
        label = Text()
        label.append(" │ ", style=f"bold {GREEN}")
        label.append("agent ", style=f"bold {GREEN}")
        self.query_one("#messages", MessageLog).add(Horizontal(
            Static(label, id="stream-label"),
            CircularSpinner(id="stream-spinner"),
            id="stream-row"))

    def _stream_set_thinking(self, text: str):
        log = self.query_one("#messages", MessageLog)
        box = log.query("#think-box")
        if not box:
            # Mount carries the text: querying the child in the same tick
            # races AwaitMount (child not in DOM yet).
            log.add(Collapsible(
                Static(Text(text, style="grey50"), id="think-text"),
                title="💭 Thinking", collapsed=True, id="think-box"))
            return
        log.query("#think-text").first().update(Text(text, style="grey50"))
        log.scroll_end(animate=False)

    def _stream_set_text(self, text: str):
        log = self.query_one("#messages", MessageLog)
        for spinner in log.query("#stream-spinner"):
            spinner.remove()
        body = log.query("#stream-text")
        if not body:
            log.add(Static(text, id="stream-text"))
            return
        body.first().update(text)
        log.scroll_end(animate=False)

    def _finish_stream_ui(self, full_text: str):
        log = self.query_one("#messages", MessageLog)
        for wid in ("#stream-row", "#stream-text", "#think-box"):
            for w in log.query(wid):
                w.remove()
        if full_text.strip():
            self._add_agent_md(full_text)

    def _stream_cleanup(self):
        try:
            log = self.query_one("#messages", MessageLog)
            for wid in ("#stream-row", "#stream-text", "#think-box"):
                for w in log.query(wid):
                    w.remove()
        except Exception:
            pass

    def _set_processing(self, processing: bool):
        self._processing = processing
        inp = self.query_one("#input")
        if processing:
            inp.disabled = True
            inp.placeholder = "Processing..."
        else:
            inp.disabled = False
            inp.placeholder = "Type a message...  (Enter send · Ctrl+P commands)"
            inp.focus()
        self._update_topbar()

    def action_clear(self):
        log = self.query_one("#messages", MessageLog)
        for w in list(log.children):
            w.remove()
        self._msg_count = 0
        self._tool_count = 0
        self._update_topbar()
        self._add_system_msg("History cleared.")

    def action_status(self):
        self._add_status()

    def action_cancel(self):
        """Request cancellation of the current stream (checked between events)."""
        if self._processing:
            self._cancel_requested = True

    def action_quit(self):
        self._cleanup()
        self.exit()

    def _cleanup(self):
        if self._web_proc and self._web_proc.poll() is None:
            self._web_proc.terminate()
            self._web_proc = None
        if self.agent:
            try:
                from core.learning import save_learnings
                save_learnings(self.agent.history)
            except Exception:
                pass


def run_tui(agent=None, config=None):
    """Launch the TUI."""
    app = HelloChusquisTUI(agent=agent, config=config)
    app.run()
