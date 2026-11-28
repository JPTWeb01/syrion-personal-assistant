# ADR-0008: Pin the runtime to Python 3.13 with uv

**Status:** Accepted · **Date:** 2026-11-28

## Context
The system Python is 3.14.3. Some later dependencies, notably faster-whisper/CTranslate2 for voice
and NVML bindings, may lag in shipping wheels for the newest Python. uv 0.13.9 is installed and can
manage per-project interpreters.

## Decision
The runtime pins Python **3.13** (`.python-version`, `requires-python`) and is managed with uv. If
3.13 lacks a required wheel at the time, fall back to 3.12 by a new ADR. Move to 3.14 once every
dependency supports it.

## Consequences
- Reproducible environments, independent of the system Python.
- Wheel availability is checked again whenever a native dependency is added.
