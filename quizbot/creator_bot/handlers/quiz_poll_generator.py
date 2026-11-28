
"""
PSCGram — Saved Quiz to Telegram Native Poll Generator

Creates native Telegram quiz polls from quizzes saved by the Creator Bot.

Features:
- Send polls to your own private chat
- Send to another user's private chat
- Send to a Telegram group
- Send to a Telegram channel
- Send all questions or a selected question range
- Attach PSCGram Join button to every poll
- Preserve original question and option wording
- Skip invalid questions rather than silently changing their wording
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from pyrogram import Client, filters
from pyrogram.enums import PollType
from pyrogram.types import (
    CallbackQuery,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from quizbot.database import QuizRepository, get_db

logger = logging.getLogger(__name__)

JOIN_KEYBOARD = InlineKeyboardMarkup(
    [
        [
            InlineKeyboardButton(
                "📢 Join: @psc_gram",
                url="https://t.me/psc_gram",
            )
        ]
    ]
)

# Temporary sessions are kept in memory.
# If the bot restarts, the user can start the generation process again.
_POLL_SESSIONS: dict[int, dict[str, Any]] = {}


def _owner_or_admin(user_id: int) -> bool:
    from quizbot.shared import config

    return (
        user_id == config.OWNER_ID
        or user_id in config.ADMIN_IDS
    )


def _keyboard(rows):
    return InlineKeyboardMarkup(rows)


def _main_keyboard(qid: str, uid: int):
    return _keyboard(
        [
            [
                InlineKeyboardButton(
                    "👤 My Private Chat",
                    callback_data=f"pollgen:dest:self:{qid}:{uid}",
                )
            ],
            [
                InlineKeyboardButton(
                    "👥 Another User",
                    callback_data=f"pollgen:dest:user:{qid}:{uid}",
                )
            ],
            [
                InlineKeyboardButton(
                    "👥 Telegram Group",
                    callback_data=f"pollgen:dest:group:{qid}:{uid}",
                )
            ],
            [
                InlineKeyboardButton(
                    "📢 Telegram Channel",
                    callback_data=f"pollgen:dest:channel:{qid}:{uid}",
                )
            ],
            [
                InlineKeyboardButton(
                    "❌ Cancel",
                    callback_data=f"pollgen:cancel:{qid}:{uid}",
                )
            ],
        ]
    )


def _range_keyboard(qid: str, uid: int):
    return _keyboard(
        [
            [
                InlineKeyboardButton(
                    "📚 All Questions",
                    callback_data=f"pollgen:range:all:{qid}:{uid}",
                )
            ],
            [
                InlineKeyboardButton(
                    "🔢 Select Question Range",
                    callback_data=f"pollgen:range:custom:{qid}:{uid}",
                )
            ],
            [
                InlineKeyboardButton(
                    "❌ Cancel",
                    callback_data=f"pollgen:cancel:{qid}:{uid}",
                )
            ],
        ]
    )


def _confirm_keyboard(qid: str, uid: int):
    return _keyboard(
        [
            [
                InlineKeyboardButton(
                    "✅ Generate Polls",
                    callback_data=f"pollgen:confirm:{qid}:{uid}",
                )
            ],
            [
                InlineKeyboardButton(
                    "❌ Cancel",
                    callback_data=f"pollgen:cancel:{qid}:{uid}",
                )
            ],
        ]
    )


async def _get_authorized_quiz(qid: str, uid: int):
    repo = QuizRepository(get_db())
    quiz = await repo.get(qid)

    if not quiz:
        return None

    if quiz.get("creator_id") != uid and not _owner_or_admin(uid):
        return None

    return quiz


async def start_poll_generation(
    c: Client,
    cb: CallbackQuery,
    qid: str,
    uid: int,
):
    """Start the poll-generation process from the selected quiz menu."""

    if cb.from_user.id != uid:
        await cb.answer(
            "This selection is not yours.",
            show_alert=True,
        )
        return

    quiz = await _get_authorized_quiz(qid, uid)

    if not quiz:
        await cb.answer(
            "Quiz not found or you are not authorized.",
            show_alert=True,
        )
        return

    questions = quiz.get("questions") or []

    if not questions:
        await cb.answer(
            "This quiz has no questions.",
            show_alert=True,
        )
        return

    _POLL_SESSIONS[uid] = {
        "qid": qid,
        "stage": "destination",
        "question_count": len(questions),
        "target_type": None,
        "target_chat_id": None,
        "start": 0,
        "end": len(questions),
    }

    await cb.message.edit_text(
        "📊 **Generate Telegram Quiz Polls**\n\n"
        f"📚 Quiz: **{str(quiz.get('quiz_name', 'Unnamed'))[:100]}**\n"
        f"❓ Questions: **{len(questions)}**\n\n"
        "**Where should the polls be sent?**",
        reply_markup=_main_keyboard(qid, uid),
    )

    await cb.answer()


async def pollgen_callback(c: Client, cb: CallbackQuery):
    """Handle poll generator buttons."""

    try:
        parts = cb.data.split(":")
        action = parts[1]
        uid = int(parts[-1])
        qid = parts[-2]
    except (ValueError, IndexError, AttributeError):
        await cb.answer("Invalid request.", show_alert=True)
        return

    if cb.from_user.id != uid:
        await cb.answer(
            "This menu belongs to another user.",
            show_alert=True,
        )
        return

    session = _POLL_SESSIONS.get(uid)

    if action != "start" and (
        not session or session.get("qid") != qid
    ):
        await cb.answer(
            "Session expired. Open Generate Polls again.",
            show_alert=True,
        )
        return

    if action == "start":
        await start_poll_generation(c, cb, qid, uid)
        return

    if action == "cancel":
        _POLL_SESSIONS.pop(uid, None)
        await cb.message.edit_text("❌ Poll generation cancelled.")
        await cb.answer()
        return

    if action == "dest":
        destination = parts[2]

        if destination == "self":
            session["target_type"] = "private"
            session["target_chat_id"] = uid
            session["stage"] = "range"

            await cb.message.edit_text(
                "✅ Destination: **Your private chat with this bot**\n\n"
                "Choose which questions to send:",
                reply_markup=_range_keyboard(qid, uid),
            )
            await cb.answer()
            return

        if destination not in ("user", "group", "channel"):
            await cb.answer("Invalid destination.", show_alert=True)
            return

        session["target_type"] = destination
        session["stage"] = "target"

        prompt = await cb.message.reply_text(
            "📩 **Enter the destination**\n\n"
            "Send the Telegram username or chat ID.\n\n"
            "Examples:\n"
            "`@username`\n"
            "`@groupusername`\n"
            "`-1001234567890`\n\n"
            "For another private user, that user must have started "
            "this bot first.\n"
            "For a group or channel, this bot must already be added. "
            "For a channel, it must have permission to post.",
            reply_markup=ForceReply(
                selective=True,
                placeholder="@username or chat ID",
            ),
        )

        session["prompt_id"] = prompt.id
        await cb.answer()
        return

    if action == "range":
        selection = parts[2]

        if selection == "all":
            session["start"] = 0
            session["end"] = session["question_count"]
            session["stage"] = "confirm"

            await _show_confirmation(cb, qid, uid, session)
            return

        if selection == "custom":
            session["stage"] = "range_input"

            prompt = await cb.message.reply_text(
                "🔢 **Enter the question range**\n\n"
                "Examples:\n"
                "`1-10`\n"
                "`5-25`\n"
                "`20-40`",
                reply_markup=ForceReply(
                    selective=True,
                    placeholder="Example: 1-10",
                ),
            )

            session["prompt_id"] = prompt.id
            await cb.answer()
            return

    if action == "confirm":
        if session.get("stage") != "confirm":
            await cb.answer("Invalid session.", show_alert=True)
            return

        quiz = await _get_authorized_quiz(qid, uid)

        if not quiz:
            _POLL_SESSIONS.pop(uid, None)
            await cb.message.edit_text(
                "❌ Quiz not found or authorization failed."
            )
            await cb.answer()
            return

        await cb.answer("Starting poll generation...")
        await _send_generated_polls(
            c,
            cb.message,
            uid,
            quiz,
            session,
        )
        return

    await cb.answer("Unknown action.", show_alert=True)


async def _show_confirmation(
    cb: CallbackQuery,
    qid: str,
    uid: int,
    session: dict,
):
    start = session["start"] + 1
    end = session["end"]
    count = end - session["start"]

    destination = session.get("target_type", "unknown")

    if destination == "private":
        destination_text = "Your private chat"
    elif destination == "user":
        destination_text = "Another user's private chat"
    elif destination == "group":
        destination_text = "Telegram group"
    else:
        destination_text = "Telegram channel"

    await cb.message.edit_text(
        "📊 **Confirm Poll Generation**\n\n"
        f"📍 Destination: **{destination_text}**\n"
        f"🔢 Questions: **{start} to {end}**\n"
        f"📊 Total polls: **{count}**\n\n"
        "Each question will be sent as an individual "
        "Telegram quiz poll.\n\n"
        "The PSCGram Join button will be attached to every poll.\n\n"
        "⚠️ Make sure the bot can send messages to the destination.",
        reply_markup=_confirm_keyboard(qid, uid),
    )

    await cb.answer()


async def pollgen_reply_handler(c: Client, m: Message):
    """Receive a destination or question range entered by the user."""

    uid = m.from_user.id
    session = _POLL_SESSIONS.get(uid)

    if not session:
        return

    if not m.reply_to_message:
        return

    if m.reply_to_message.id != session.get("prompt_id"):
        return

    value = (m.text or "").strip()

    if not value:
        await m.reply("Please enter a valid value.")
        return

    qid = session["qid"]
    stage = session.get("stage")

    if stage == "target":
        try:
            chat = await c.get_chat(value)
        except Exception as exc:
            logger.warning("Could not resolve poll destination %r: %s", value, exc)
            await m.reply(
                "❌ I could not access that destination.\n\n"
                "Check the username or chat ID and try again. "
                "Make sure the bot has been added to the group or channel."
            )
            return

        chat_type = str(getattr(chat, "type", "")).lower()
        expected = session.get("target_type")

        if expected == "user" and "private" not in chat_type:
            await m.reply("❌ Please enter a private user's username or ID.")
            return

        if expected == "group" and not any(
            item in chat_type for item in ("group", "supergroup")
        ):
            await m.reply("❌ Please enter a Telegram group or supergroup.")
            return

        if expected == "channel" and "channel" not in chat_type:
            await m.reply("❌ Please enter a Telegram channel.")
            return

        session["target_chat_id"] = chat.id
        session["stage"] = "range"

        await m.reply(
            "✅ Destination found:\n"
            f"**{getattr(chat, 'title', None) or getattr(chat, 'first_name', None) or value}**\n\n"
            "Now choose which questions to send:",
            reply_markup=_range_keyboard(qid, uid),
        )
        return

    if stage == "range_input":
        match = re.fullmatch(r"\s*(\d+)\s*[-–]\s*(\d+)\s*", value)

        if not match:
            await m.reply(
                "❌ Invalid range. Use a format like `1-10`."
            )
            return

        first = int(match.group(1))
        last = int(match.group(2))
        total = session["question_count"]

        if first < 1 or last < first or last > total:
            await m.reply(
                f"❌ Invalid range. This quiz contains {total} questions."
            )
            return

        session["start"] = first - 1
        session["end"] = last
        session["stage"] = "confirm"

        await m.reply(
            "✅ Question range selected.",
        )

        await m.reply(
            "📊 **Confirm Poll Generation**\n\n"
            f"🔢 Questions: **{first} to {last}**\n"
            f"📊 Total polls: **{last - first + 1}**\n\n"
            "Ready to generate?",
            reply_markup=_confirm_keyboard(qid, uid),
        )


def _correct_ids(question: dict, options: list[str]):
    """Return valid zero-based correct option IDs, or None if unclear."""

    value = question.get(
        "correct_option_ids",
        question.get(
            "correct_option_id",
            question.get("correct_option"),
        ),
    )

    if value is None:
        return None

    values = value if isinstance(value, (list, tuple, set)) else [value]
    result = []

    for item in values:
        if isinstance(item, bool):
            return None

        if isinstance(item, int):
            index = item
        else:
            raw = str(item).strip()

            if raw.isdigit():
                index = int(raw)
            else:
                try:
                    index = options.index(raw)
                except ValueError:
                    return None

        if index < 0 or index >= len(options):
            return None

        if index not in result:
            result.append(index)

    return result or None


def _prepare_question(question: dict):
    """Validate a saved question without rewriting its wording."""

    if not isinstance(question, dict):
        return None, "Invalid question data"

    text = question.get("question")

    if not isinstance(text, str) or not text.strip():
        return None, "Question text is missing"

    options = question.get("options")

    if not isinstance(options, (list, tuple)):
        return None, "Options are missing"

    # Telegram native polls allow 2 to 12 options.
    if not 2 <= len(options) <= 12:
        return None, "Telegram requires 2 to 12 options"

    if any(not isinstance(option, str) or not option.strip() for option in options):
        return None, "An option is empty or invalid"

    # Do not truncate or modify the source text.
    if len(text) > 300:
        return None, "Question exceeds Telegram's 300-character limit"

    if any(len(option) > 100 for option in options):
        return None, "An option exceeds Telegram's 100-character limit"

    correct_ids = _correct_ids(question, list(options))

    if not correct_ids:
        return None, "Correct answer is missing or invalid"

    return {
        "question": text,
        "options": list(options),
        "correct_ids": correct_ids,
        "explanation": str(question.get("explanation") or ""),
    }, None


async def _send_generated_polls(
    c: Client,
    status_message: Message,
    uid: int,
    quiz: dict,
    session: dict,
):
    """Send the selected questions as individual Telegram quiz polls."""

    qid = session["qid"]
    target = session.get("target_chat_id")

    if target is None:
        await status_message.edit_text(
            "❌ Destination is missing. Start again."
        )
        _POLL_SESSIONS.pop(uid, None)
        return

    questions = quiz.get("questions") or []
    start = session["start"]
    end = session["end"]
    selected = questions[start:end]

    sent = 0
    skipped = []

    await status_message.edit_text(
        "⏳ **Generating Telegram Quiz Polls...**\n\n"
        f"📚 Quiz: **{str(quiz.get('quiz_name', 'Unnamed'))[:100]}**\n"
        f"📊 Total questions: **{len(selected)}**"
    )

    for number, question in enumerate(selected, start=start + 1):
        prepared, error = _prepare_question(question)

        if error:
            skipped.append((number, error))
            continue

        try:
            poll_args = {
                "chat_id": target,
                "question": prepared["question"],
                "options": prepared["options"],
                "type": PollType.QUIZ,
                "is_anonymous": True,
                "reply_markup": JOIN_KEYBOARD,
            }

            correct_ids = prepared["correct_ids"]

            if len(correct_ids) == 1:
                poll_args["correct_option_id"] = correct_ids[0]
            else:
                poll_args["correct_option_ids"] = correct_ids
                poll_args["allows_multiple_answers"] = True

            explanation = prepared["explanation"]

            # Telegram limits poll explanations to 200 characters.
            # Preserve longer explanations by sending them separately.
            if explanation and len(explanation) <= 200:
                poll_args["explanation"] = explanation

            await c.send_poll(**poll_args)
            sent += 1

            if explanation and len(explanation) > 200:
                await c.send_message(
                    target,
                    f"📝 **Explanation — Question {number}**\n\n{explanation}",
                    reply_markup=JOIN_KEYBOARD,
                )

            # Avoid sending polls too quickly.
            await asyncio.sleep(1.2)

        except Exception as exc:
            logger.exception(
                "Failed to send generated poll for question %s",
                number,
            )
            skipped.append((number, f"Telegram send failed: {str(exc)[:120]}"))

    _POLL_SESSIONS.pop(uid, None)

    result = [
        "✅ **Poll Generation Finished**",
        "",
        f"📚 **Quiz:** {str(quiz.get('quiz_name', 'Unnamed'))[:100]}",
        f"📊 Selected questions: **{len(selected)}**",
        f"✅ Polls sent: **{sent}**",
        f"⚠️ Questions skipped/failed: **{len(skipped)}**",
    ]

    if skipped:
        result.extend(["", "**Skipped questions:**"])

        for number, reason in skipped[:20]:
            result.append(f"• Q{number}: {reason}")

        if len(skipped) > 20:
            result.append(
                f"• And {len(skipped) - 20} more..."
            )

    result.extend(
        [
            "",
            "📢 PSCGram Join button was attached to each successfully sent poll.",
        ]
    )

    await status_message.edit_text("\n".join(result))


def register(app: Client):
    """Register poll-generation callbacks and reply handler."""

    app.on_callback_query(
        filters.regex(r"^pollgen:")
    )(pollgen_callback)

        app.on_message(
        filters.private & filters.text & ~filters.command()
    )(pollgen_reply_handler)
