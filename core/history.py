_ENCODER = None
_ENCODER_LOADED = False


def _get_encoder():
    """Load tiktoken lazily: BPE ranks cost ~90ms, only needed for counts."""
    global _ENCODER, _ENCODER_LOADED
    if not _ENCODER_LOADED:
        _ENCODER_LOADED = True
        try:
            import tiktoken
            _ENCODER = tiktoken.get_encoding("cl100k_base")
        except ImportError:
            _ENCODER = None
    return _ENCODER


class History:
    def __init__(self, max_entries: int = 100):
        self.messages: list[dict] = []
        self.max_entries = max_entries
        self.encoder = _ENCODER
        self._timestamps: list[float] = []

    def _now(self) -> float:
        """Return current timestamp."""
        import time
        return time.time()

    def add(self, role: str, content: str):
        """Add message. Backward compatible with existing calls."""
        self.messages.append({"role": role, "content": content})
        self._timestamps.append(self._now())
        self._trim()

    def _trim(self):
        """Keep only last max_entries, always preserving first system message."""
        if len(self.messages) <= self.max_entries:
            return
        if self.messages and self.messages[0].get("role") == "system":
            if self.max_entries == 1:
                self.messages = [self.messages[0]]
                self._timestamps = [self._timestamps[0]]
            else:
                self.messages = [self.messages[0]] + self.messages[-(self.max_entries - 1):]
                self._timestamps = [self._timestamps[0]] + self._timestamps[-(self.max_entries - 1):]
        else:
            self.messages = self.messages[-self.max_entries:]
            self._timestamps = self._timestamps[-self.max_entries:]

    def get(self) -> list[dict]:
        """Return messages. Backward compatible."""
        return self.messages

    def clear(self):
        """Clear all history."""
        self.messages = []
        self._timestamps = []

    def get_token_count(self, messages: list[dict]) -> int:
        """Approximate token count for a list of messages."""
        text = " ".join([msg.get("content", "") for msg in messages if msg.get("content")])
        encoder = self.encoder or _get_encoder()
        if encoder:
            return len(encoder.encode(text))
        return len(text) // 4

    def _trim_message(self, message: dict, max_tokens: int) -> dict:
        """Shorten a message so it still fits the remaining token budget."""
        content = str(message.get("content", "") or "")
        budget = max(0, int(max_tokens))
        if budget <= 0:
            # Budget already spent by the system prompt: keep the head of the
            # question instead of dropping it entirely.
            trimmed = content[:2000]
        else:
            encoder = self.encoder or _get_encoder()
            if encoder:
                ids = encoder.encode(content)
                trimmed = content if len(ids) <= budget else encoder.decode(ids[:budget])
            else:
                limit = budget * 4
                trimmed = content if len(content) <= limit else content[:limit]
        return {**message, "content": trimmed}

    def optimize_context(self, max_tokens: int = 4000) -> list[dict]:
        """Optimize history to fit within max_tokens. Safe against missing messages."""
        optimized: list[tuple[int, dict]] = []
        current_count = 0

        # Always include system message
        has_system = self.messages and self.messages[0].get("role") == "system"
        if has_system:
            optimized.append((0, self.messages[0]))
            current_count += self.get_token_count([self.messages[0]])

        # Keep the original position of every message so the chronological
        # order survives without relying on object identity.
        entries = [(i, m) for i, m in enumerate(self.messages) if m.get("role") != "system"]
        newest_index = entries[-1][0] if entries else None

        # Add recent messages backwards
        for index, message in reversed(entries):
            msg_tokens = self.get_token_count([message])
            if current_count + msg_tokens > max_tokens:
                if index == newest_index:
                    # Never drop the newest turn: without the current question
                    # the model has nothing to answer. Trim it to the budget.
                    trimmed = self._trim_message(message, max_tokens - current_count)
                    optimized.append((index, trimmed))
                    current_count += self.get_token_count([trimmed])
                continue
            optimized.append((index, message))
            current_count += msg_tokens

        optimized.sort(key=lambda pair: pair[0])
        return [message for _, message in optimized]

    def get_user_inputs(self) -> list[str]:
        """Return list of all user inputs."""
        return [msg.get("content", "") for msg in self.messages if msg.get("role") == "user"]
