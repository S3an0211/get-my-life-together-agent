"""Expense logging plugin: /spent, /money, and "spent 80 on boba" via Claude."""

from __future__ import annotations

from datetime import datetime

from .. import expenses as ex
from ..plugin import Action, Command, Plugin, Reply


class ExpensesPlugin(Plugin):
    name = "expenses"
    description = "Log spending and see where money goes"

    def commands(self):
        return {
            "spent": Command(self.cmd_spent, "/spent <amount> <note> [#category]  e.g. `/spent 150 lunch`"),
            "money": Command(self.cmd_money, "/money [days]  spending summary (default 7 days)"),
        }

    def actions(self):
        return {
            "log_expense": Action(
                self.act_log,
                '{"type": "log_expense", "amount": 120, "category": "food", "note": "lunch"}',
            )
        }

    async def cmd_spent(self, args: list[str]) -> Reply | str:
        parsed = ex.parse_expense(" ".join(args))
        if not parsed:
            return "Usage: `/spent 150 lunch` or `/spent 990 shoes #shopping`"
        amount, cat, note = parsed
        eid = self.store.add_expense(amount, cat, note)
        return f"💸 `{eid}` {amount:,.0f} · {cat}" + (f" · {note}" if note else "")

    async def cmd_money(self, args: list[str]) -> str:
        days = int(args[0]) if args and args[0].isdigit() else 7
        return ex.summary(self.store, self.s.tz, self.ctx.now(), days)

    def act_log(self, a: dict) -> str:
        amount = float(a["amount"])
        cat = a.get("category") or "other"
        eid = self.store.add_expense(amount, cat, a.get("note") or "")
        return f"💸 `{eid}` {amount:,.0f} · {cat}"

    def evening(self, now: datetime) -> str:
        return ex.summary(self.store, self.s.tz, now, 1)


PLUGIN = ExpensesPlugin
