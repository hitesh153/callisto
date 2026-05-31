import asyncio
import unittest
from types import SimpleNamespace

from pipecat.frames.frames import TranscriptionFrame

from pipeline.bot_pipeline import TranscriptCoordinator, diarized_transcript_segments


def _frame(text, words=None, user_id=""):
    result = None
    if words is not None:
        result = SimpleNamespace(
            channel=SimpleNamespace(
                alternatives=[
                    SimpleNamespace(words=words),
                ],
            ),
        )
    return TranscriptionFrame(text, user_id, "2026-04-24T00:00:00Z", result=result)


def _word(text, speaker=None, punctuated=None):
    return SimpleNamespace(
        word=text,
        punctuated_word=punctuated,
        speaker=speaker,
    )


class DiarizedTranscriptSegmentsTest(unittest.TestCase):
    def test_groups_contiguous_words_by_speaker(self):
        frame = _frame(
            "Hi there I agree",
            words=[
                _word("hi", speaker=0.0, punctuated="Hi"),
                _word("there", speaker=0.0, punctuated="there."),
                _word("i", speaker=1.0, punctuated="I"),
                _word("agree", speaker=1.0, punctuated="agree."),
            ],
        )

        self.assertEqual(
            diarized_transcript_segments(frame),
            [
                ("Speaker 1", "Hi there."),
                ("Speaker 2", "I agree."),
            ],
        )

    def test_supports_dict_results_from_deepgram(self):
        frame = _frame(
            "Yes no",
            words=[
                {"word": "yes", "punctuated_word": "Yes.", "speaker": 0},
                {"word": "no", "punctuated_word": "No.", "speaker": 1},
            ],
        )

        self.assertEqual(
            diarized_transcript_segments(frame),
            [
                ("Speaker 1", "Yes."),
                ("Speaker 2", "No."),
            ],
        )

    def test_falls_back_when_no_speaker_metadata_exists(self):
        frame = _frame("Plain transcript", user_id="")

        self.assertEqual(
            diarized_transcript_segments(frame),
            [("Participant", "Plain transcript")],
        )

    def test_preserves_transport_user_id_as_fallback_speaker(self):
        frame = _frame("Plain transcript", user_id="Ada")

        self.assertEqual(
            diarized_transcript_segments(frame),
            [("Ada", "Plain transcript")],
        )


class _DummySession:
    def __init__(self):
        self.transcript = []
        self.statuses = []

    def append_transcript(self, entry):
        self.transcript.append(entry)

    def update_status(self, status):
        self.statuses.append(status)


class TranscriptCoordinatorTest(unittest.IsolatedAsyncioTestCase):
    async def test_named_caption_suppresses_matching_stt_fallback(self):
        session = _DummySession()
        coordinator = TranscriptCoordinator(
            session,
            prefer_named_captions=True,
            bot_name="Aria",
            fallback_delay_secs=0.01,
        )

        coordinator.on_stt("Speaker 1", "Hello there")
        coordinator.on_caption("Hitesh", "Hello there.")
        await asyncio.sleep(0.03)
        await coordinator.close()

        self.assertEqual(len(session.transcript), 1)
        self.assertEqual(session.transcript[0].speaker, "Hitesh")
        self.assertEqual(session.transcript[0].text, "Hello there.")

    async def test_stt_fallback_appends_when_no_named_caption_arrives(self):
        session = _DummySession()
        coordinator = TranscriptCoordinator(
            session,
            prefer_named_captions=True,
            bot_name="Aria",
            fallback_delay_secs=0.01,
        )

        coordinator.on_stt("Speaker 1", "No captions available")
        await asyncio.sleep(0.03)
        await coordinator.close()

        self.assertEqual(len(session.transcript), 1)
        self.assertEqual(session.transcript[0].speaker, "Speaker 1")
        self.assertEqual(session.transcript[0].text, "No captions available")

    async def test_bot_caption_echo_is_ignored(self):
        session = _DummySession()
        coordinator = TranscriptCoordinator(
            session,
            prefer_named_captions=True,
            bot_name="Aria",
            fallback_delay_secs=0.01,
        )

        coordinator.on_bot_spoken("I can help with that.")
        coordinator.on_caption("Aria", "I can help with that.")
        coordinator.on_caption("Someone Else", "I can help with that.")
        await coordinator.close()

        self.assertEqual(session.transcript, [])


if __name__ == "__main__":
    unittest.main()
