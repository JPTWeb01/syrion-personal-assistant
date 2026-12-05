"""Voice on this PC (ADR-0051): status, push-to-talk transcription and spoken replies.

Every route needs a dashboard session; the two POSTs also need the runtime's own Origin. They are
plain HTTP routes on the runtime, so they work only on this PC: the relay carries none of them.

``POST /api/voice/transcribe`` takes ``audio/wav`` (16 kHz, mono, 16-bit, at most 60 s) and returns
the text for the owner to review; the audio stays in memory and is gone when the request ends.
``POST /api/voice/speak`` takes ``{"text"}`` (at most 1000 characters) and returns ``audio/wav``.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, CurrentSession
from syrion_runtime.voice import (
    MAX_SECONDS,
    SPEAK_CHARS,
    AudioError,
    VoiceError,
    VoiceService,
    read_wav,
)
from syrion_runtime.voice.audio import MAX_WAV_BYTES

router = APIRouter(prefix="/api/voice", responses=ERRORS)

STATUS = {
    "audio_format": 400,
    "audio_too_short": 400,
    "audio_too_long": 413,
    "nothing_to_say": 400,
    "text_too_long": 413,
    "invalid_request": 400,
    "busy": 429,
    "stopped": 409,
    "voice_not_installed": 409,
    "voice_changed": 409,
}


class VoiceStatusResponse(BaseModel):
    listen: bool  # the speech-to-text model is installed
    speak: bool  # the Piper voice is installed
    model: str  # the Whisper model, e.g. base.en
    max_seconds: int
    speak_chars: int


class TranscriptResponse(BaseModel):
    text: str  # empty when no speech was heard
    seconds: float


class SpeakRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=SPEAK_CHARS)


def _voice(request: Request) -> VoiceService:
    voice: VoiceService = request.app.state.voice
    return voice


@router.get("", operation_id="getVoiceStatus", response_model=VoiceStatusResponse)
def voice_status(request: Request, _: CurrentSession) -> VoiceStatusResponse:
    voice = _voice(request)
    return VoiceStatusResponse(
        listen=voice.can_listen(),
        speak=voice.can_speak(),
        model=voice.whisper_name,
        max_seconds=MAX_SECONDS,
        speak_chars=SPEAK_CHARS,
    )


async def _audio_body(request: Request) -> bytes:
    """The request body, refused as soon as it is larger than one minute of audio."""
    origin = request.headers.get("origin", "").lower().rstrip("/")
    if origin not in request.app.state.post_origins:
        raise VoiceError("invalid_origin")
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "audio/wav":
        raise VoiceError("audio_format")
    length = request.headers.get("content-length")
    if length is None or not length.isdigit():
        raise VoiceError("invalid_request")
    if int(length) > MAX_WAV_BYTES:
        raise VoiceError("audio_too_long")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_WAV_BYTES:
            raise VoiceError("audio_too_long")
    return bytes(body)


@router.post(
    "/transcribe",
    operation_id="transcribeVoice",
    response_model=TranscriptResponse,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"audio/wav": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def transcribe(request: Request, _: CurrentSession) -> TranscriptResponse:
    data = await _audio_body(request)
    try:
        samples = read_wav(data)
    except AudioError as error:
        raise VoiceError(error.code) from error
    del data
    found = await asyncio.to_thread(_voice(request).transcribe, samples)
    return TranscriptResponse(text=found.text, seconds=found.seconds)


@router.post(
    "/speak",
    operation_id="speakText",
    dependencies=SAME_ORIGIN,
    response_class=Response,
    responses={200: {"content": {"audio/wav": {"schema": {"type": "string", "format": "binary"}}}}},
)
async def speak(body: SpeakRequest, request: Request, _: CurrentSession) -> Response:
    wav = await asyncio.to_thread(_voice(request).speak, body.text)
    return Response(content=wav, media_type="audio/wav", headers={"cache-control": "no-store"})


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(VoiceError)
    async def voice_error(_: Request, error: VoiceError) -> JSONResponse:
        status = 403 if error.code == "invalid_origin" else STATUS.get(error.code, 400)
        return JSONResponse({"error": error.code}, status_code=status)
