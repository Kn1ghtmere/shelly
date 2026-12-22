from dataclasses import dataclass, field


@dataclass
class Intent:
    """One parsed line: what to do (verb), what it's about (args), extras (options)."""

    verb: str
    args: list[str] = field(default_factory=list)
    options: dict[str, str] = field(default_factory=dict)
    raw: str = ""
    line_number: int | None = None
    # 'in' chains. Key "" belongs to the args ("tools in assets in D:" ->
    # {"": ["assets", "D:"]}); other keys belong to that option ("to X in Y").
    containers: dict[str, list[str]] = field(default_factory=dict)
    quoted_args: list[bool] = field(default_factory=list)
    quoted_options: dict[str, bool] = field(default_factory=dict)
    quoted_containers: dict[str, list[bool]] = field(default_factory=dict)

    def arg_is_quoted(self, index: int) -> bool:
        return index < len(self.quoted_args) and self.quoted_args[index]

    def option_is_quoted(self, name: str) -> bool:
        return self.quoted_options.get(name, False)

    @property
    def target(self) -> str | None:
        return self.args[0] if self.args else None

    @property
    def rest(self) -> list[str]:
        return self.args[1:]

    @property
    def text(self) -> str:
        return " ".join(self.args)

    def items(self) -> list[str]:
        """The args split at the word 'and':  a and my b.txt  ->  ['a', 'my b.txt']"""
        return [item for item, _ in self.items_with_quotes()]

    def items_with_quotes(self) -> list[tuple[str, bool]]:
        groups: list[tuple[str, bool]] = []
        current: list[str] = []
        quotes: list[bool] = []

        def flush() -> None:
            groups.append((" ".join(current), len(current) == 1 and quotes[0]))

        for index, arg in enumerate(self.args):
            quoted = self.arg_is_quoted(index)
            if arg.lower() == "and" and not quoted and current:
                flush()
                current = []
                quotes = []
            else:
                current.append(arg)
                quotes.append(quoted)
        if current:
            flush()
        return groups
