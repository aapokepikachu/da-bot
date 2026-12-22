# Milo / ui_common.py: the pieces every button-by-button screen shares (the Surprise setup, /host, /meet): one base class and one date-and-time window.
# This file is one PART of bot.py: bot.py loads every part, in order, into ONE shared namespace (see README, section 36). Don't run it on its own.

# ---------------------------------------------------------------------------
# Button-by-button screens
# ---------------------------------------------------------------------------
PEOPLE_PER_PAGE = 15                                                   # name buttons per page: 3 rows of 5 (the other 2 rows hold the controls)


class OwnerView(discord.ui.View):
    """Base of every screen that one person walks through with buttons: only that person can press, and the same helpers everywhere.

    A subclass writes `_render()` (it clears and re-adds its buttons and returns the embed) and sets `cancel_text`. A screen with steps
    sets `self.step` and uses `_steps_nav`; a screen that lets people pick names uses `selected`, `page` and `_people_buttons`.
    """
    cancel_text = "✖️ Cancelled. Nothing was sent."

    def __init__(self, owner_id: int, timeout: float = 600) -> None:
        super().__init__(timeout=timeout)
        self.owner_id = owner_id
        self.done = False
        self.selected: set[int] = set()
        self.page = 0

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def _render(self) -> discord.Embed:                                # pragma: no cover (every screen writes its own)
        raise NotImplementedError

    def current_embed(self) -> discord.Embed:
        return self._render()

    def _add(self, label: str, cb, row: int, style=discord.ButtonStyle.secondary, emoji: str | None = None, disabled: bool = False) -> None:
        btn = discord.ui.Button(label=label, style=style, emoji=emoji, row=row, disabled=disabled)
        btn.callback = cb
        self.add_item(btn)

    async def _show(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(content=None, embed=self._render(), view=self)

    async def _go(self, interaction: discord.Interaction, step: str) -> None:
        self.step = step
        await self._show(interaction)

    async def _cancel(self, interaction: discord.Interaction) -> None:
        if self.done:
            return
        self.done = True
        self.stop()
        await interaction.response.edit_message(content=self.cancel_text, embed=None, view=None)

    def _setter(self, attr: str, value):
        """A button callback that sets one attribute and redraws the screen (the green 'chosen' button comes from the redraw)."""
        async def cb(interaction: discord.Interaction) -> None:
            setattr(self, attr, value)
            await self._show(interaction)
        return cb

    def _steps_nav(self, steps: tuple, row: int, next_ok: bool = True, next_label: str = "Next") -> None:
        """Back (not on the first screen), Next and Cancel."""
        i = steps.index(self.step)
        if i:
            self._add("Back", lambda it: self._go(it, steps[i - 1]), row, emoji="◀️")
        self._add(next_label, lambda it: self._go(it, steps[i + 1]), row, discord.ButtonStyle.primary, emoji="▶️", disabled=not next_ok)
        self._add("Cancel", self._cancel, row, discord.ButtonStyle.danger, emoji="✖️")

    # ---- picking people ----
    def _selection_changed(self) -> None:
        """Called after the selection changed (a screen can react, e.g. forget that 'Everyone' was pressed)."""

    def _people_buttons(self, people: list) -> int:
        """One toggle button per person on the current page (green = selected). Returns the number of pages."""
        pages = max(1, -(-len(people) // PEOPLE_PER_PAGE))
        self.page = min(self.page, pages - 1)
        for k, m in enumerate(people[self.page * PEOPLE_PER_PAGE:(self.page + 1) * PEOPLE_PER_PAGE]):
            name = (m.display_name or str(m.id))[:20] + (" (you)" if m.id == self.owner_id else "")
            self._add(name, self._toggle(m.id), k // 5, discord.ButtonStyle.success if m.id in self.selected else discord.ButtonStyle.secondary)
        return pages

    def _toggle(self, uid: int):
        async def cb(interaction: discord.Interaction) -> None:
            self.selected.symmetric_difference_update({uid})
            self._selection_changed()
            await self._show(interaction)
        return cb

    async def _clear(self, interaction: discord.Interaction) -> None:
        self.selected.clear()
        self._selection_changed()
        await self._show(interaction)

    def _page_move(self, delta: int):
        async def cb(interaction: discord.Interaction) -> None:
            self.page += delta
            await self._show(interaction)
        return cb

    def _page_buttons(self, pages: int, row: int = 3) -> None:
        """Clear / Previous people / More people."""
        self._add("Clear", self._clear, row, emoji="🧹", disabled=not self.selected)
        self._add("Previous people", self._page_move(-1), row, emoji="⬅️", disabled=self.page == 0)
        self._add("More people", self._page_move(1), row, emoji="➡️", disabled=self.page >= pages - 1)


class DateTimeModal(discord.ui.Modal):
    """The small window where someone types a date and a 24-hour time. `apply(timestamp)` runs when it is valid, then the screen redraws."""
    day = discord.ui.TextInput(label="Date (year-month-day)", min_length=8, max_length=10)
    clock = discord.ui.TextInput(label="Time (24-hour, hour:minute)", min_length=3, max_length=5)

    def __init__(self, screen: OwnerView, title: str, current_ts: int, max_days: int, apply) -> None:
        super().__init__(title=title)
        self.screen, self.max_days, self.apply = screen, max_days, apply
        local = datetime.fromtimestamp(current_ts or (int(time.time()) + 3600), _LIMIT_TZ)
        self.day.default, self.clock.default = local.strftime("%Y-%m-%d"), local.strftime("%H:%M")
        self.day.placeholder, self.clock.placeholder = self.day.default, self.clock.default

    async def on_submit(self, interaction: discord.Interaction) -> None:
        when = _parse_local_dt(f"{str(self.day.value).strip()} {str(self.clock.value).strip()}")
        now = int(time.time())
        if when is None:
            msg = f"❌ I couldn't read that. Use a date like `{self.day.placeholder}` and a time like `{self.clock.placeholder}`. Press the 📅 button to try again."
        elif when < now + 60:
            msg = "❌ That time has already passed. Pick a time at least a minute from now."
        elif when > now + self.max_days * 86400:
            msg = f"❌ That is too far away (the limit is {self.max_days} days)."
        else:
            self.apply(when)
            await self.screen._show(interaction)
            return
        await interaction.response.send_message(msg, ephemeral=True)
