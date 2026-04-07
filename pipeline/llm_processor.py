"""
Callisto — LLM Processor (OpenAI GPT-4o)
Custom Pipecat FrameProcessor that:
  - Receives TranscriptionFrame (text from Deepgram)
  - Maintains per-session conversation history
  - Calls OpenAI API asynchronously
  - Emits TextFrame (text for Cartesia TTS)
  - Fires callbacks for transcript broadcasting
  - Gates input while bot is speaking (prevents audio feedback loop)
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional

from openai import AsyncOpenAI
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    TextFrame,
    TranscriptionFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

logger = logging.getLogger(__name__)

MAX_HISTORY_TURNS = 20   # Keep last N complete turns to stay within context window
MAX_TOKENS = 256         # Shorter responses = faster generation + more natural speech
SPEAKING_COOLDOWN_SEC = 0.5  # Safety net only (dual BlackHole devices prevent hardware feedback)
MIN_TRANSCRIPT_LENGTH = 3    # Ignore very short fragments (often artifacts)


class OpenAILLMProcessor(FrameProcessor):
    """
    Listens for TranscriptionFrame, calls OpenAI GPT-4o, emits TextFrame.

    Audio feedback gate:
      Because BlackHole routes bot TTS output back to the same input device,
      we track BotStartedSpeakingFrame / BotStoppedSpeakingFrame (sent upstream
      by the output transport) and suppress any transcriptions while the bot is
      speaking — plus a short cooldown after it stops.

    on_transcript_in  — called when speech is heard from meeting participants
    on_transcript_out — called when the bot produces a response (for transcript display)
    """

    def __init__(
        self,
        api_key: str,
        system_prompt: str,
        model: str = "gpt-4o",
        on_transcript_in: Optional[Callable[[str, str], None]] = None,
        on_transcript_out: Optional[Callable[[str], None]] = None,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self._client = AsyncOpenAI(api_key=api_key)
        self._system_prompt = system_prompt
        self._model = model
        self._history: list[dict] = [
            {"role": "system", "content": system_prompt}
        ]
        self._on_transcript_in = on_transcript_in
        self._on_transcript_out = on_transcript_out

        # Audio feedback gate state
        self._bot_speaking = False
        self._bot_stopped_speaking_at: float = 0.0

    def _should_gate_input(self) -> bool:
        """Return True if we should ignore transcriptions (bot speaking or cooldown)."""
        if self._bot_speaking:
            return True
        if self._bot_stopped_speaking_at > 0:
            elapsed = asyncio.get_event_loop().time() - self._bot_stopped_speaking_at
            if elapsed < SPEAKING_COOLDOWN_SEC:
                return True
        return False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        # Track bot speaking state from upstream frames
        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
            logger.debug("Audio gate: bot started speaking — input gated")
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
            self._bot_stopped_speaking_at = asyncio.get_event_loop().time()
            logger.debug("Audio gate: bot stopped speaking — cooldown %.1fs", SPEAKING_COOLDOWN_SEC)
            await self.push_frame(frame, direction)
            return

        if not isinstance(frame, TranscriptionFrame):
            await self.push_frame(frame, direction)
            return

        text = frame.text.strip()
        if not text or len(text) < MIN_TRANSCRIPT_LENGTH:
            return

        # Gate: drop transcriptions that are the bot hearing itself
        if self._should_gate_input():
            logger.info("[Gated] Dropping transcription while bot speaking: %s", text[:80])
            return

        participant = getattr(frame, "user_id", "participant")
        logger.info("[Heard] %s: %s", participant, text)

        if self._on_transcript_in:
            self._on_transcript_in(participant, text)

        # Add user message to conversation history
        self._history.append({"role": "user", "content": text})

        # Keep history bounded (system prompt + last N*2 messages)
        if len(self._history) > 1 + MAX_HISTORY_TURNS * 2:
            self._history = [self._history[0]] + self._history[-(MAX_HISTORY_TURNS * 2):]

        # Call OpenAI
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                max_tokens=MAX_TOKENS,
                messages=self._history,
            )
            reply = response.choices[0].message.content.strip()
        except Exception as e:
            logger.error("OpenAI API error: %s", e)
            reply = "Sorry, I had a technical issue. Could you repeat that?"

        logger.info("[Bot] %s", reply)
        self._history.append({"role": "assistant", "content": reply})

        if self._on_transcript_out:
            self._on_transcript_out(reply)

        await self.push_frame(LLMFullResponseStartFrame())
        await self.push_frame(TextFrame(text=reply))
        await self.push_frame(LLMFullResponseEndFrame())
