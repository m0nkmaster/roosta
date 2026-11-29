"""Bounded JSONL framing for the foreground harness stdout pipe."""
import asyncio
import json
import re
import time


CHUNK = 64 * 1024
EVENT_LIMIT = 16 * 1024 * 1024
TURN_LIMIT = 64 * 1024 * 1024

# Scan only structural bytes. The runtime still owns and sees the original images.
_OUTSIDE = re.compile(rb'["{}]')
_INSIDE = re.compile(rb'["\\]')
_NON_BASE64 = re.compile(rb'[^a-zA-Z0-9+/=]')


class DataField:
    def __init__(self, offset):
        self.offset = offset
        self.raw = bytearray()
        self.binary = True


class EventBuffer:
    """Hold JSON text and defer string-valued data fields until their object identifies them."""

    def __init__(self):
        self.data = bytearray()
        self.objects = []
        self.fields = {}
        self.deferred = 0
        self.string_start = None
        self.escaped = False
        self.key_end = None
        self.field = None

    def write(self, part):
        field = self.field
        if field is None:
            self.data.extend(part)
            if len(self.data) > EVENT_LIMIT:
                raise ValueError("AI runtime event exceeded the retained output limit")
            return
        if field.binary and _NON_BASE64.search(part):
            field.binary = False
        if field.raw is not None:
            if self.deferred + len(part) <= EVENT_LIMIT:
                field.raw.extend(part)
                self.deferred += len(part)
            else:
                self.deferred -= len(field.raw)
                field.raw = None

    def close_object(self):
        start = self.objects.pop()
        field = self.fields.pop(start, None)
        if field is None:
            return
        try:
            obj = json.loads(self.data[start:])
        except (ValueError, RecursionError):
            obj = {}
        image = obj.get("type") == "image" or (
            obj.get("type") == "base64" and str(obj.get("media_type", "")).startswith("image/"))
        if field.raw is not None:
            self.deferred -= len(field.raw)
        if not (image and field.binary):
            self.restore(field)

    def restore(self, field):
        if field.raw is None or len(self.data) + len(field.raw) > EVENT_LIMIT:
            raise ValueError("AI runtime event exceeded the retained output limit")
        self.data[field.offset:field.offset] = field.raw

    def finish(self):
        # An incomplete object never established that its data was an image.
        for field in reversed(self.fields.values()):
            self.restore(field)
        return self.data

    def append(self, part):
        pos = 0
        while pos < len(part):
            inside = self.string_start is not None
            if self.escaped:
                self.write(part[pos:pos + 1])
                self.escaped = False
                pos += 1
                continue
            token = (_INSIDE if inside else _OUTSIDE).search(part, pos)
            end = token.start() if token else len(part)
            self.write(part[pos:end])
            if token is None:
                break
            char = token[0]
            pos = end + 1
            if inside and char == b'\\':
                self.write(char)
                self.escaped = True
            elif inside:
                self.key_end = (len(self.data) + 1 if self.field is None
                                and len(self.data) - self.string_start == 5
                                and self.data[-4:] == b'data' else None)
                self.field = None
                self.write(char)
                self.string_start = None
            elif char == b'"':
                is_data = (self.objects and self.key_end is not None
                           and self.data[self.key_end:].strip() == b':')
                self.string_start = len(self.data)
                self.write(char)
                if is_data:
                    start = self.objects[-1]
                    previous = self.fields.get(start)
                    if previous is not None:
                        self.restore(previous)
                        self.deferred -= len(previous.raw)
                    self.field = self.fields[start] = DataField(len(self.data))
                self.key_end = None
            else:
                self.key_end = None
                self.write(char)
                if char == b'{':
                    if len(self.objects) >= 512:
                        raise ValueError("AI runtime event nested too deeply")
                    self.objects.append(len(self.data) - 1)
                elif self.objects:
                    self.close_object()


async def lines(reader, *, idle, deadline, maximum, awaiting_policy):
    frame = EventBuffer()
    retained = 0
    policy_deadline = time.monotonic() + 30
    while True:
        before_prompt = awaiting_policy()
        expires = min(deadline, policy_deadline) if before_prompt else deadline
        remaining = expires - time.monotonic()
        try:
            chunk = await asyncio.wait_for(reader.read(CHUNK), remaining if before_prompt else min(idle, remaining))
        except asyncio.TimeoutError:
            if before_prompt:
                raise ValueError("Pi did not confirm its permission policy; repair the runtime in Settings") from None
            if time.monotonic() >= deadline:
                raise ValueError(f"AI turn exceeded {maximum:g}s") from None
            raise ValueError("AI runtime stopped responding; retry this connection") from None
        parts = chunk.split(b'\n')
        for index, part in enumerate(parts):
            frame.append(part)
            if index < len(parts) - 1 or (not chunk and frame.data):
                line = frame.finish()
                if chunk:
                    line.append(10)
                retained += len(line)
                if retained > TURN_LIMIT:
                    raise ValueError("AI turn exceeded the retained output limit")
                yield line
                frame = EventBuffer()
        if not chunk:
            return
