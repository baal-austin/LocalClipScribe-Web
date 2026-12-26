"""Local Qwen only. Keep original text for any section with uncertain coverage."""
import asyncio
import re
import json
from difflib import SequenceMatcher

from app.core.domain import TokenUsage
from app.services.summaries import Content

MAX_LOCAL = 30000


def sections(text):
    while len(text)>360:
        end=max(text.rfind(mark,180,360) for mark in "。？！；.!?\n")+1 or 360
        yield text[:end]
        text=text[end:]
    if text:
        yield text


def safe_correction(original, value):
    # A one-character edit can reverse a decision or change an amount.
    anchors = r"[0-9]+(?:[.][0-9]+)?|不|没|未|无|否|禁止|拒绝"
    return bool(value and 0.75*len(original)<=len(value)<=1.4*len(original)
                and re.findall(anchors, original) == re.findall(anchors, value)
                and SequenceMatcher(None, original, value, autojunk=False).ratio() >= .72)


def grounded(content, passage):
    names = set(re.findall(r"说话人\s*([0-9]+)", passage))
    fields = [content.overview, content.idea, *content.points,
              content.details or "", content.conclusion or ""]
    if not set(re.findall(r"说话人\s*([0-9]+)", " ".join(fields))) <= names:
        # Preserve verifiable dialogue if the model invented participants.
        lines = [line.strip() for line in passage.splitlines() if line.strip()]
        content.overview = "人物编号无法核对，以下保留原文摘录。"
        content.idea = "请依据原文核实发言归属。"
        content.details = passage
        content.conclusion = None
        content.points = [line[:500] for line in lines[:3]]
    content.points = list(dict.fromkeys(content.points))
    return content


async def while_active(work, pulse, interval=15):
    # Retain ownership until the bounded CPU child exits, even on lease loss.
    task = asyncio.create_task(work)
    try:
        while not (await asyncio.wait({task}, timeout=interval))[0]:
            if not await asyncio.to_thread(pulse):
                raise ValueError("run no longer active")
        return task.result()
    finally:
        await asyncio.gather(task, return_exceptions=True)


async def organize(text, complete, heartbeat, gpu_options, *, dialogue=None):
    if len(text)>MAX_LOCAL:
        raise ValueError("local text too long")
    inputs=outputs=0
    async def infer(part, correction=False):
        nonlocal inputs,outputs
        if not await asyncio.to_thread(heartbeat):
            raise ValueError("run no longer active")
        options = {"correction_only": True} if correction else {}
        answer=await asyncio.to_thread(complete,part,gpu_options=gpu_options,**options)
        inputs+=answer.usage.input_tokens
        outputs+=answer.usage.output_tokens
        if answer.finish_reason!="stop" or len(answer.content)>6000 or "\x00" in answer.content:
            raise ValueError("incomplete local result")
        if correction:
            data = json.loads(answer.content)
            return data["corrected"] if isinstance(data, dict) and isinstance(data.get("corrected"), str) else ""
        return grounded(Content.model_validate_json(answer.content), part)

    corrected=[]
    blocks=[]
    block=""
    preserved=[]
    for number,part in enumerate(sections(text),1):
        if not part.strip():
            corrected.append(part)
            continue
        value=await infer(part, correction=True)
        if len(block)+len(part)>4200:
            blocks.append(block)
            block=""
        block+=part
        if not safe_correction(part, value):
            value=part
            preserved.append(number)
        corrected.append(value)
    if not block:
        raise ValueError("empty source")
    blocks.append(block)
    if dialogue:
        if len(dialogue)>90000:
            raise ValueError("dialogue too long")
        blocks = []
        block = ""
        for line in dialogue.splitlines(keepends=True):
            if block and len(block)+len(line)>4200:
                blocks.append(block)
                block=""
            for i in range(0,len(line),4200):
                if i:
                    blocks.append(block)
                    block=""
                block+=line[i:i+4200]
        blocks.append(block)
    # Read original passages, never summaries of the short correction calls.
    chapters=[await infer(part) for part in blocks]
    if len(chapters)==1:
        final=chapters[0]
    else:
        # Synthesize the overview only. Preserve each passage's detailed account.
        details=[c.details or "\n".join(c.points) for c in chapters]
        budget=7200//len(chapters)
        final=await infer("\n\n".join(
            (c.overview+"\n"+c.idea+"\n"+"\n".join(c.points))[:budget] for c in chapters
        ))
        final.details="\n\n".join(details)
        if len(final.details)>30000:
            raise ValueError("oversized details")
    final.corrected="\n".join(corrected)
    final.preserved=preserved
    final.device="gpu" if gpu_options is not None else "cpu"
    if "\x00" in final.plain() or "\x00" in final.corrected:
        raise ValueError("invalid local output")
    return final,TokenUsage(inputs,outputs)
