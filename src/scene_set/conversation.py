"""Handles one incoming message from start to finish.

The model only talks and records what it understood. After it has finished, code decides
whether the plan locks, moves or waits, and writes the announcements.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import datetime

from scene_set import config, logic, messages
from scene_set.agent import prompts
from scene_set.agent.chat import ChatAgent, ChatReply
from scene_set.agent.tools import Turn, friend_tools, organiser_tools, recipients
from scene_set.logic import Action, Decision, NudgeKind
from scene_set.messages import Outgoing
from scene_set.models import Member, Plan
from scene_set.service import PlanService
from scene_set.store import ChatTurn, ConflictError, PlanStore

HISTORY_TURNS = 12
JOIN_MESSAGE = re.compile(r"^\s*JOIN-([A-Z0-9]{6})\s*$", re.IGNORECASE)
STOP_MESSAGE = re.compile(r"^\s*(stop|unsubscribe|opt out)[\s.!]*$", re.IGNORECASE)


class Conversation:
    def __init__(
        self,
        store: PlanStore,
        chat: ChatAgent,
        clock: Callable[[], datetime],
        bot_number: str,
        on_reply: Callable[[ChatReply], None] = lambda reply: None,
    ) -> None:
        """`on_reply` is called after each model turn, for logging and cost tracking."""
        self._store = store
        self._service = PlanService(store, clock)
        self._chat = chat
        self._clock = clock
        self._bot_number = bot_number
        self._on_reply = on_reply

    def handle(self, phone: str, name: str, text: str) -> list[Outgoing]:
        """Process one message and return everything that should be sent because of it."""
        outgoing = self._respond(phone, name, text)
        # Announcements go into the recipient's history too, so a later "yes, works" makes sense.
        self._store.append_chat(phone, [ChatTurn("user", text)], self._clock())
        for message in outgoing:
            turn = ChatTurn("assistant", message.text)
            self._store.append_chat(message.phone, [turn], self._clock())
        return outgoing

    def sweep(self, plan_id: str) -> list[Outgoing]:
        """The scheduled check: lock at the deadline, then nudge anyone who is due."""
        plan = self._store.get_plan(plan_id)
        now = self._clock()
        if plan is None or logic.is_over(plan, now):
            return []
        outgoing = self._settle(plan, self._coming(plan))
        plan = self._store.get_plan(plan_id)
        assert plan is not None
        for member in self._store.list_members(plan_id):
            if member.phone == plan.organiser_phone:
                continue
            due = logic.next_nudge(plan, member, now, config.timings())
            if due is None or due.at > now:
                continue
            self._store.record_nudge(plan_id, member.phone, now)
            final = due.kind is NudgeKind.FINAL
            text = messages.nudge(plan, member, logic.open_slots(plan, now), final)
            outgoing.append(self._to_member(plan, member.phone, text))
        for message in outgoing:
            self._store.append_chat(message.phone, [ChatTurn("assistant", message.text)], now)
        return outgoing

    def _respond(self, phone: str, name: str, text: str) -> list[Outgoing]:
        if match := JOIN_MESSAGE.match(text):
            return self._join(phone, name, match.group(1))
        plan = self._service.current_plan(phone)
        if plan is None:
            return self._talk_without_plan(phone, name, text)
        self._store.record_inbound(plan.plan_id, phone, self._clock())
        coming_before = self._coming(plan)
        if plan.organiser_phone == phone:
            outgoing = self._talk_to_organiser(plan, text)
        elif STOP_MESSAGE.match(text):
            self._service.opt_out(plan.plan_id, phone)
            outgoing = [self._to_member(plan, phone, messages.OPTED_OUT)]
        else:
            outgoing = self._talk_to_friend(plan, phone, text)
        return [*outgoing, *self._settle(plan, coming_before)]

    # --- Talking --------------------------------------------------------------------------

    def _join(self, phone: str, name: str, code: str) -> list[Outgoing]:
        try:
            plan = self._service.join(code, phone, name)
        except ValueError as error:
            return [Outgoing(phone, str(error))]
        if plan.organiser_phone == phone:
            return [Outgoing(phone, "That's your own plan. Share the link with your friends!")]
        organiser = self._member(plan, plan.organiser_phone)
        text = messages.welcome(plan, self._member(plan, phone).name, organiser.name)
        return [self._to_member(plan, phone, text)]

    def _talk_without_plan(self, phone: str, name: str, text: str) -> list[Outgoing]:
        turn = self._turn(phone, name)
        facts = prompts.no_plan_facts(name, self._clock())
        tools = organiser_tools(turn, None)
        outgoing = [Outgoing(phone, self._ask(prompts.ORGANISER_PROMPT, facts, turn, text, tools))]
        created = self._service.current_plan(phone)
        if created:
            outgoing.append(Outgoing(phone, messages.join_link(created, self._bot_number)))
        return outgoing

    def _talk_to_organiser(self, plan: Plan, text: str) -> list[Outgoing]:
        organiser = self._member(plan, plan.organiser_phone)
        turn = self._turn(organiser.phone, organiser.name)
        facts = prompts.organiser_facts(
            self._service.status(plan.plan_id),
            self._store.list_members(plan.plan_id),
            organiser,
            self._clock(),
        )
        tools = organiser_tools(turn, plan)
        answer = self._ask(prompts.ORGANISER_PROMPT, facts, turn, text, tools)
        return [Outgoing(organiser.phone, answer), *turn.outbox]

    def _talk_to_friend(self, plan: Plan, phone: str, text: str) -> list[Outgoing]:
        friend = self._member(plan, phone)
        organiser = self._member(plan, plan.organiser_phone)
        turn = self._turn(phone, friend.name)
        facts = prompts.friend_facts(plan, friend, organiser.name, self._clock())
        answer = self._ask(prompts.FRIEND_PROMPT, facts, turn, text, friend_tools(turn, plan))
        return [self._to_member(plan, phone, answer)]

    def _ask(
        self, prompt: str, facts: str, turn: Turn, text: str, tools: Sequence[Callable[..., object]]
    ) -> str:
        history = self._store.recent_chat(turn.phone, HISTORY_TURNS)
        reply = self._chat.reply(prompt, facts, history, text, tools)
        self._on_reply(reply)
        return reply.text or messages.FALLBACK

    def _turn(self, phone: str, name: str) -> Turn:
        return Turn(self._service, self._store, self._clock, phone, name)

    # --- Deciding and announcing ----------------------------------------------------------

    def _settle(self, plan: Plan, coming_before: Sequence[str]) -> list[Outgoing]:
        """Apply the next decision. A reopened plan is decided again straight away."""
        try:
            decision = self._service.advance(plan.plan_id)
            moved = decision.action is Action.REOPEN
            if moved:
                decision = self._service.advance(plan.plan_id)
        except ConflictError:
            return []  # another worker applied the change and is announcing it
        announcements = self._announce(plan.plan_id, decision, moved, coming_before)
        if moved and decision.action is not Action.LOCK:
            return [*self._to_all(plan, messages.reopened(plan)), *announcements]
        return announcements

    def _announce(
        self, plan_id: str, decision: Decision, moved: bool, coming_before: Sequence[str]
    ) -> list[Outgoing]:
        plan = self._store.get_plan(plan_id)
        assert plan is not None
        if decision.action is Action.ASK_ORGANISER and self._service.log_if_new(plan_id, decision):
            return [Outgoing(plan.organiser_phone, messages.needs_organiser(decision.reason))]
        if decision.action is Action.PROPOSE_COMPROMISE:
            return self._ask_about_compromise(plan, decision)

        members = self._store.list_members(plan_id)
        coming = self._coming(plan)
        attending = messages.names(members, coming)
        if decision.action is Action.LOCK and decision.slot:
            return self._to_all(plan, messages.locked(plan, decision.slot, attending, moved))
        dropped = messages.names(members, set(coming_before) - set(coming))
        if decision.action is Action.KEEP and decision.slot and dropped:
            text = messages.still_on(plan, decision.slot, dropped, attending)
            return self._to_all(plan, text)
        return []

    def _ask_about_compromise(self, plan: Plan, decision: Decision) -> list[Outgoing]:
        slot = decision.slot
        assert slot is not None and slot.shifted_from is not None
        members = self._store.list_members(plan.plan_id)
        pending = logic.pending_members(plan, members, self._clock())
        could_come = len(logic.score_slot(slot, members).yes) + len(pending)
        text = messages.compromise(slot, plan.slot(slot.shifted_from), could_come)
        return [self._to_member(plan, member.phone, text) for member in pending]

    # --- Helpers --------------------------------------------------------------------------

    def _coming(self, plan: Plan) -> tuple[str, ...]:
        """Phones of everyone confirmed for the locked slot; empty while undecided."""
        if plan.locked_slot is None:
            return ()
        members = self._store.list_members(plan.plan_id)
        return logic.score_slot(plan.slot(plan.locked_slot), members).yes

    def _to_all(self, plan: Plan, text: str) -> list[Outgoing]:
        friends = recipients(plan, self._store.list_members(plan.plan_id))
        phones = [plan.organiser_phone, *(friend.phone for friend in friends)]
        return [self._to_member(plan, phone, text) for phone in phones]

    def _to_member(self, plan: Plan, phone: str, text: str) -> Outgoing:
        if phone != plan.organiser_phone:
            organiser = self._member(plan, plan.organiser_phone)
            text = messages.from_assistant(organiser.name, text)
        return Outgoing(phone, text)

    def _member(self, plan: Plan, phone: str) -> Member:
        member = self._store.get_member(plan.plan_id, phone)
        if member is None:
            raise KeyError("That person isn't part of this plan")
        return member
