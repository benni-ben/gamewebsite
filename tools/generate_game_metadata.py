"""This script will fill games with empty descriptions with AI descriptions and tags from a small local LLM.

games.json maps a game name to [description, tags, optional cover url].
Only entries whose description or tags are empty get generated; existing
values and cover URLs are never changed. The file is saved after every
generated entry so an interrupted run can be resumed.
"""

import argparse
import json
import os
import re
import sys
import time

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAMES_PATH = os.path.join(ROOT, "games.json")
MODEL_ID = "Qwen/Qwen2.5-0.5B-Instruct" #probably should switch to a newer model

SYSTEM = (
    "You write short catalog entries for browser games. "
    "Reply with exactly two lines and nothing else:\n"
    "DESCRIPTION: <one sentence, under 30 words, describing the game>\n"
    "TAGS: <5 to 7 lowercase comma-separated tags, such as genre, 2d, 3d>"
)

def build_prompt(name):
    return f'Game title: "{name}"'


def parse(text):
    text = text.replace("\\n", "\n")
    # The model sometimes puts "Tags:" on the same line as the description,
    # so the description must stop at a newline or at a mid-line "tags:".
    # "Tags:" sometimes shares the description line, and a handful of titles
    # get a "Genre:" line instead of "Description:" (e.g. "Thing Arena 3").
    match = re.search(r"(?P<label>description|genre):\s*(.+?)(?:\n|\s*tags:|$)", text, re.I)
    tags = re.search(r"tags:\s*(.+)", text, re.I)
    if not match:
        return None
    if not tags:
        # "Need For Speed Most Wanted" outputs only a Genre line; reuse its words as tags.
        if match.group(1).lower() != "genre":
            return None
        tag_text = match.group(2)
    else:
        tag_text = tags.group(1)
    description = match.group(2).strip().strip('"')
    if match.group(1).lower() == "genre":
        description = f"A game in the {description} genre."
    tag_list = [t.strip().lower().strip('"').strip(".") for t in tag_text.replace("/", ",").split(",")]
    tag_list = [t.replace(" ", "-") for t in tag_list if t]
    if not description or not tag_list:
        return None
    return description, ", ".join(tag_list[:7])


def generate(model, tokenizer, name):
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": build_prompt(name)},
    ]
    text = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    inputs = tokenizer(text, return_tensors="pt")
    with torch.no_grad():
        out = model.generate(
            **inputs,
            max_new_tokens=90,
            do_sample=False,
            repetition_penalty=1.1,
            pad_token_id=tokenizer.eos_token_id,
        )
    return tokenizer.decode(out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True)


def save(games):
    # Write to a temp file and swap it in, so a crash mid-write cannot corrupt games.json.
    tmp = GAMES_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(games, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, GAMES_PATH)


def needs_fill(entry):
    description = entry[0] if len(entry) > 0 else ""
    tags = entry[1] if len(entry) > 1 else ""
    return not description.strip() or not tags.strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="max games to process (0 = all)")
    parser.add_argument("--dry-run", action="store_true", help="print results, do not write games.json")
    args = parser.parse_args()

    torch.set_num_threads(os.cpu_count() or 1)
    with open(GAMES_PATH, encoding="utf-8") as f:
        games = json.load(f)

    todo = [name for name, entry in games.items() if needs_fill(entry)]
    if args.limit:
        todo = todo[: args.limit]
    print(f"{len(todo)} games need metadata", flush=True)
    if not todo:
        return

    tokenizer = AutoTokenizer.from_pretrained(MODEL_ID)
    model = AutoModelForCausalLM.from_pretrained(MODEL_ID, torch_dtype=torch.float32)
    model.eval()

    done = failed = 0
    for i, name in enumerate(todo, 1):
        start = time.time()
        result = None
        for _ in range(2):
            result = parse(generate(model, tokenizer, name))
            if result:
                break
        elapsed = time.time() - start
        if not result:
            failed += 1
            print(f"[{i}/{len(todo)}] FAILED to parse: {name!r}", flush=True)
            continue

        description, tags = result
        entry = games[name]
        while len(entry) < 2:
            entry.append("")
        if not entry[0].strip():
            entry[0] = description
        if not entry[1].strip():
            entry[1] = tags
        done += 1
        print(f"[{i}/{len(todo)}] {elapsed:.1f}s {name!r}: {entry[0]} | {entry[1]}", flush=True)

        if not args.dry_run:
            save(games)

    print(f"done={done} failed={failed}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
