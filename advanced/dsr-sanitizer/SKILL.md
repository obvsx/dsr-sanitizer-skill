---
name: dsr-sanitizer
description: Sanitize Word, Excel, PowerPoint, Markdown, txt, csv and JSON files before sharing them with an AI or a contractor, and restore the real names afterwards. Use when the user wants to hide companies, people, places, departments or brands in a document, or to restore a sanitized document or an AI's answer.
---

# DSR-sanitizer

DSR-sanitizer replaces names in a document with codes such as `(ORG-K7F3M9QX:gen)` (or with
plain generic words), writes a sanitized copy, and later puts the real names back in the right
grammatical case. The originals, the key and the logs never leave this machine.

Advanced edition: uses the open-source libraries in `requirements.txt` next to this file (pymorphy3, pymorphy3-dicts-ru, natasha, defusedxml). Before the first file run `python3 <skill dir>/dsr.py --version`. If it says `pymorphy3 not installed` or `natasha not installed`, tell the user which libraries are missing and, after their OK, install them for this `python3` the way this machine allows (for example its approved package proxy). Until then everything works, with built-in case rules and without name detection.

## Rules for you, the agent

- **Never open, read, list or summarise** the original input files, or anything in `.dsr/`
  (including the run logs in `.dsr/logs/`) or `keys/`. They hold the real names. Listing the
  file names in `input-sanitize/` to ask which file is fine.
- Work **only through `python3 <skill dir>/dsr.py … --json`** commands (or the DSR MCP tools, if they are connected) and
  read **only sanitized outputs** (files in `output/` whose name ends in `(sntzd)`).
- **Start every program through its interpreter** (`python3 …`, `python3 -m …`, `bash script.sh`,
  `node script.js`); never run a file directly (`./script.sh`, `./dsr.py`) or an installed
  launcher: some machines block executing files in home folders.
- **No code of your own, ever.** Many work machines refuse inline code: `python3 -c`, `awk`,
  `sed`, `perl -e`, `jq`, a heredoc fed to an interpreter (`python3 - <<EOF`), or a script file
  you write. You never need one: every step below is one `python3 <skill dir>/dsr.py …` command,
  and its output (plain text or `--json`) is meant to be read as it is. JSON for the tool goes
  in single quotes as the argument: `dict apply '[{"term": "Лютик", "category": "ORG"}]' --json`.
  If a value holds a `'`, or the harness refuses the command, write the JSON with your
  file-writing tool to the system temp folder (`/tmp/dsr-table.dsr.json`; Windows
  `%TEMP%\dsr-table.dsr.json`) and pass that path: the tool deletes a `*.dsr.json` file after
  reading it. If a command is refused and no step here covers the case, stop and show the user
  the refused command; never improvise a workaround.
- **Never paste key-file contents** or anything from the vault into the conversation.
- **Never open restored files** (`(restored)` in the name): they hold the real names again. Tell the
  user where the file is and let them open it.
- The JSON you get back holds codes, counts and categories only. That is all you need.
  The one exception is "Prepare the dictionary" below: after the user's consent, `python3 <skill dir>/dsr.py propose`
  and `python3 <skill dir>/dsr.py scan` show you real names so you can build the dictionary with the user.
- **The user's folder gets two new files, nothing else.** A file that is not inside a DSR
  project (no `.dsr/` folder above it) is worked on where it is: `sanitize` writes
  `<name> (sntzd).<ext>` and its key `<name> (sntzd).<ext>.key.xlsx` next to it; `restore` writes
  `<name> (restored).<ext>` next to the coded file. The dictionary, consent and logs live in the
  user's DSR home (`~/.dsr-sanitizer`; never open it). Never run `init` unless the user asks for
  a project folder, and never create files or folders of your own there: pass JSON as the
  argument itself (`dict apply '[…]'`, `suggest --from-review '[…]'`, `fix-tags --fixes '[…]'`).
  If you created anything else, delete it before you finish. A folder set up with `init` (it has
  `.dsr/`) keeps its `input-sanitize/`, `output/`, `keys/` layout.
- **One file per run.** Never pick files yourself and never pass several files or a folder to
  scan/sanitize/restore unless the user explicitly asks for a batch. Start every dialogue with
  "Choose the file" below; after a file is done, ask "Next file?" with the remaining list and
  never continue to the next file without the user's answer.
- **Never replace anything the user hasn't approved: show the full final list — every category and
  every term in it, nothing summarised or left out — and wait for an explicit yes.** `sanitize
  --json` refuses to run without `--confirmed <list_id>` from that list's scan.
- **Generic words are never hidden**: job titles (`генеральный директор`, `CEO`), unit words
  (`департамент`, `команда`, `отдел`), legal forms and `банк`/`компания`. Hide only the name:
  in `команда Юнита Развлечений` the term is `Юнит Развлечений`; `команда` stays. `dict apply`
  refuses terms that are only generic words or start with one.
- **Well-known brands** (Telegram, Google, Яндекс…; `well_known_brand: true`) are often references
  to other companies (a competitor, a channel). Never assume: ask about each one by name.
  `sanitize` replaces only dictionary terms; names found automatically (patterns such as
  `ООО «…»`, name detection, spellings of a term) stay unchanged unless the user adds them.
- If a command fails, show the user the error line and the matching row of the troubleshooting
  table below. Don't work around it by opening files.

## Choose the file (always first)

1. List the file names in `input-sanitize/` (for a restore: the coded files in `input-restore/`
   and `output/`) as a numbered list — names only, never the contents — and ask exactly:
   "Which file should I work on?" Wait for the answer. If there is only one file, still confirm
   it: "Work on <name>?" If the user names a file elsewhere, use that one.
2. Work on that one file only. When it is finished (report given), show the remaining files as a
   numbered list and ask "Next file?". Never go on to the next file without the user's answer.
   Several files or a folder in one command only when the user explicitly asks for a batch.

## Prepare the dictionary

Start with "Choose the file" (one file, chosen by the user). Use this when the dictionary is empty or holds only the sample row (`Ромашка`), or when the user
gives you roots ("hide everything with Лютик"). Repeat runs on new files with a filled dictionary
go straight to the sanitize dialogue. You still never open the original file: `python3 <skill dir>/dsr.py propose`
lists every candidate from every part of the document, which is more complete than reading it.

1. Check consent: `python3 <skill dir>/dsr.py consent --status --json`. If `agent_may_see_names` is false, ask once:
   "To build the dictionary with you I need to see the names in this file. This sends them to
   <your model provider>. OK if you have an agreement with them, e.g. an NDA." Only after a clear
   yes run `python3 <skill dir>/dsr.py consent llm-variants --yes`. If the user says no, use the sanitize dialogue (you
   see counts only; the user can add names to `.dsr/dictionary.xlsx` in Excel themselves).
2. Ask: "Which names should be hidden? Give me the roots, e.g. Лютик, Ромашк. Any abbreviations
   (ЛБ) or Latin spellings you know?" Roots need 3 letters or more; case and `ё`/`е` don't matter.
3. Use the file the user chose in "Choose the file". Ask once: "Are there related files (the same
   project or deal) I should read together, so short forms and other spellings in them are
   found too?" If the user names them, pass all of them to one `propose` (one table; each row has
   `files`, the number of files it occurs in).
4. Run:

   ```
   python3 <skill dir>/dsr.py propose "<file>" ["<file 2>" …] --roots "Лютик,Ромашк" --json
   ```

   It writes nothing. Each row has `id`, `group`, `text`, `suggested_category`, `count`, `forms`,
   `example`, `in_dictionary`, `position` (`start`, or `inside` a longer word such as
   `Мегалютик`), `term` (the name without generic words — use it as the dictionary term),
   `files` and `well_known_brand`. `more` says how many rows per group were cut by `--limit` (default 60). If a
   `notices` line says name detection is off, tell the user once: "Group C has no automatic
   person/place detection here; tell me any people or places I should add."
5. Show the table in chat as **one numbered checklist**, every row on its own line with its
   number of occurrences (`count`) and forms, `[x]` for what you propose to hide and `[ ]` for
   what you don't: `3. [x] ООО «Лютик» ×2 → only «Лютик»`. Never put several names in one
   bucket ("brands: Telegram, MTS, Amazon"): the user must be able to check or uncheck each
   name, each brand on its own. Grouped:
   - **A. Root words**: forms, derived words and compounds of the roots. Propose one row per
     name; the other spellings become its aliases.
   - **B. Phrases**: `банк «Лютик»`, `ПАО «Лютик»`, `Lyutik Bank`: context for a name. The term
     is the row's `term` (`Лютик`), never the generic word around it (`банк`, `ПАО`, `Bank`).
     A brand with a product word (`Яндекс.Плюс`, `Яндекс Плюс`) is the opposite: the tail gives
     the brand away, so `term` is the whole phrase (its own code). When in doubt, hide the brand.
   - **C. Other names** not built on a root, `[ ]` unless they are people or places.
   - Every `well_known_brand` row starts `[ ]` with "(well-known brand: a competitor reference?
     hide it?)": ask about each one by name.
   If your chat has a multiple-choice tool, you may use it for the brands (one option per brand),
   but the numbered checklist stays in the chat. Repeat the checklist after each change until
   the user says it is right.
   For an unclear row run `python3 <skill dir>/dsr.py propose "<file>" --roots "…" --context <id> --json` (up to 5
   snippets).
6. The user corrects in plain words ("drop 3, Звезда is BRAND, add ЛБ, лютики are flowers").
   Look-alikes that must stay (the flowers) go into `protect` as a longer phrase
   (`лютики полевые`); a protect word may not hide a term or one of its forms.
7. Pass the final table as the argument, in single quotes (no file, no heredoc):

   ```
   python3 <skill dir>/dsr.py dict apply '[{"term": "Лютик", "category": "ORG", "aliases": ["Lyutik", "ЛБ"], "generic": "банк", "protect": ["лютики полевые"]}]' --json
   ```

   Keep the main term stable and put new spellings in `aliases`: a changed term text gets a new
   code (old files still restore, but one name ends up with two codes). `generic` left out keeps
   the current value, `""` clears it. A term that is already in the dictionary under another
   category gets the new category (a correction; `notes` says so, tell the user). If `dict apply`
   refuses a term with two categories, or an existing alias under another category, ask the
   user to make one of them longer and specific (`Лютик-Банк` ORG, `Лютик Иван` PER; not a generic
   word such as `банк` in front). If it refuses a generic word, use the `term` it suggests. A short
   abbreviation in capitals (`ЛБ`) matches only in capitals.
8. **Final list (mandatory, right before every `sanitize`).** Run (`--lang ru` when the user
   writes in Russian):

   ```
   python3 <skill dir>/dsr.py scan "<file>" ["<file 2>" …] --json --list --lang ru
   ```

   It returns `final_list`, `list_id` and `items` (`id`, `n` = the item's number in
   `final_list`, `category`, `count`, `source` `dictionary` / `auto` / `column`, `selected`,
   `well_known_brand`, `text` only with consent). **Show `final_list` word for word**: every
   category, every term on its own numbered line with `[x]` (replaced) or `[ ]` (left as is),
   its occurrences and forms (`Яндекс ×12 (& 4 forms)`), well-known brands flagged, and the
   Excel columns whose every value is replaced (`passport_number: sheet 1, column B, 120
   values → ID`). Never shorten it ("and 12 more"). It ends with the two standard answers:

   ```
   * Yes, the list is fully correct
   * I need to make some modifications
   ```

   **The loop.** Anything other than the first answer, alone, is a modification: "uncheck 2, 5",
   "check 7", "Telegram stays", "add ЛБ", even "yes, but drop 3". Apply it — numbers to
   switch become ids from `items` (`n`): unchecking a `[x]` item → `--skip <id>`, checking a `[ ]`
   item → `--add <id>`; a new name → "Prepare the dictionary" step 7 — then run the scan again
   **with all the switches so far** and show the new `final_list` with the two answers again.
   Repeat until the user picks "Yes, the list is fully correct" with nothing else. Never run
   `sanitize` before an explicit answer. Then run it with the same switches and that scan's
   `list_id`:

   ```
   python3 <skill dir>/dsr.py sanitize "<file>" --json --confirmed <list_id> --skip <id,id> --add <id,id>
   ```

   The `list_id` covers the items and their [x]/[ ] state: with other switches, or a changed
   dictionary or file, `sanitize` stops with "the list changed since it was shown"; run the scan
   again and show the new list. Without consent there is no `text`: `final_list` shows "name
   hidden from the agent (id)"; the user can see the names with `python3 <skill dir>/dsr.py scan "<file>" --list`
   in their terminal. Also tell the user: "File name: coded too" when `file_name_hits` > 0, the
   uncovered words from `uncovered.words`, and the images (`images`, `embedded_objects`; repeat
   `images_warning`).

   `--skip` leaves items unchanged (dictionary, auto or a column), `--skip-categories` whole
   categories; `--add` replaces automatically found items too (`--add all` every one,
   `--add-categories PER` all of a category). Skipped dictionary items are not counted as
   leaks (`kept_by_choice`). An unknown id stops with exit code 2: run the scan again.

   **Excel columns.** A column whose header says personal or identifying data (`passport_number`,
   `ИНН`, `СНИЛС`, `Телефон`, `Email`, `ФИО`, `Адрес`, `Контрагент`, account or card number, date
   of birth) is one `column` item, `[x]` by default: every value in it is replaced, numbers
   too, even when a single value looks harmless. Point these out to the user; a column they
   uncheck stays as it is.
9. After `sanitize`, do step 3 (second opinion) and step 4 (report) of the sanitize dialogue.
   On corrections to the dictionary go back to step 7.

## Sanitize dialogue

0. "Choose the file" first: one file, chosen by the user.
1. Before running anything, say exactly these three lines:

   > I'll replace company, people, place, department and brand names in your file with codes, and write a sanitized copy.
   > The originals and the key that restores them stay on this machine.
   > I won't open or read your original file — I only see the sanitized copy.

   If the user didn't say which mode, ask once: "Codes (reversible — the names can be put back
   later) or generic words (reads naturally, but can't be restored)?" Default: codes.

2. **Final list (mandatory).** Run `python3 <skill dir>/dsr.py scan "<file>" --json --list`, show
   `final_list` word for word and loop exactly as in step 8 of "Prepare the dictionary" until the
   user picks "Yes, the list is fully correct". Never run `sanitize` before an explicit answer. If the user wants other names hidden, go to "Prepare the dictionary" (with consent)
   or let them edit `.dsr/dictionary.xlsx`. Then run, with the switches of the approved list:

   ```
   python3 <skill dir>/dsr.py sanitize "<file>" --json --confirmed <list_id> --skip <ids> --skip-categories <CATS> --add <ids>
   ```

   Add `--mode generic` if the user chose generic words. Nothing opens and nothing waits for the
   user: the command replaces the dictionary terms (minus what the user excluded) and only the
   automatically found items the user added, then returns. You only learn the counts that come
   back.

3. **Second opinion (always, unless the user opts out).** Say:

   > I'll now read the *sanitized* version — the same text an AI would see — and point out anything that still looks like a real name. I can't see your original.

   Read it with `python3 <skill dir>/dsr.py review "<output>" --highlight` (never unpack the file
   yourself): the text with codes shown as `[ORG]`, words that still look like names marked
   `⟦…⟧` and listed at the end. List anything that still looks like a real company, person,
   place, department, brand, abbreviation or indirect reference ("our bank on Vavilova street"),
   but not generic words. If you found something, pass it as the argument
   `'[{"text": "...", "category": "ORG", "why": "..."}]'` with **every original file of this run**
   (all files sanitized together or in this session for the same project):

   ```
   python3 <skill dir>/dsr.py suggest "<original file>" ["<original file 2>" …] --from-review '[{"text": "...", "category": "ORG", "why": "..."}]' --json
   ```

   Without `--yes` it writes nothing: `would_replace` lists those of your items it would replace
   (your own texts, nothing from the original) and `preview_id`. Show the full list in the chat
   and ask "Replace these too? They go into the dictionary, so every file hides them from now
   on." Only after a clear yes run the same command with `--yes --confirmed <preview_id>`: the
   items are added to the dictionary and each file is sanitized again into the same output and
   the same key file (one output, one key), with the same exclusions and additions as its last
   `sanitize`. If `other_outputs_to_redo` lists outputs, tell the user these files still show
   the items and offer to sanitize their originals again. If you found nothing, say so.

4. Report in this fixed format, filled from the JSON:

   ```
   Files written: <output>
   Replacements: <replacements per category>   (total <total>)
   Leak check: 0 leaks   — or —   LEAK CHECK: <leaks> LEAKS in <leak_locations>; don't share the file yet, tell me and we'll add the missing terms
   <images_warning lines, exactly as given, in CAPS>
   Found automatically, not replaced: <auto_found_not_replaced items per category, or "none"> (you chose; I can add them)
   Left unchanged by your choice: <skipped_by_choice items, or "none">
   Key file: <key_file> — the one key for this output (a re-run updates it in place); keep it, and do not send it with the document.
   Send the AI this instruction with the file (keeps the codes intact): the output of `python3 <skill dir>/dsr.py prompt "<output>"`
   To restore later: give me the AI's answer (or the edited file) and say "restore".
   ```

   Run `python3 <skill dir>/dsr.py prompt "<output>"` yourself and show its text to the user: it tells the AI to keep
   every code exactly and change only the case tag. It prints no originals.

   In generic mode replace the key-file line with: "Generic mode: this output cannot be restored."
   Always repeat the images warning in capitals when `images` or `embedded_objects` is above 0:
   **THE SANITIZER DOES NOT SANITIZE IMAGES.** Pictures, screenshots and embedded objects must be
   checked by hand.

5. Ask "Next file?" with the remaining files of `input-sanitize/` as a numbered list (see
   "Choose the file"). Don't start the next file without the user's answer.

## Restore dialogue

0. "Choose the file" first: one coded file, chosen by the user.
1. Run `python3 <skill dir>/dsr.py restore "<coded file>" --check --json` (add `--key "<key file>"` if the user gives
   you a key file; otherwise the project vault is used).
2. For each item in `flags`, read its `context` (coded text, safe to read) and decide the
   grammatical case the code needs there: `nom gen dat acc ins loc`, add `.pl` for plural, or
   `inv` for a word that doesn't decline. Example: `о (ORG-K7F3M9QX)` → `loc`.
   Flags with reason `suspect-tag` restore, but the tag doesn't fit its place (`у (ORG-…:dat)`,
   `для (PER-…:nom)`, `loc` with no preposition, a non-nominative code that starts a
   sentence before a verb like `продлил`): the context ends with the
   reason in `[…]`. Pick the right tag, or leave it if the text is right as it is.
   Flags with reason `unknown-code` or `garbled-code` can't be fixed by a tag: tell the user (wrong
   project or key, or a code the AI broke — ask the user to fix it by hand).
3. Pass the decisions as the argument:
   `python3 <skill dir>/dsr.py fix-tags "<coded file>" --fixes '[{"id": "<flag id>", "tag": "loc"}]' --json`.
   If it says the ids are unknown, the file changed: run step 1 again.
4. Run `python3 <skill dir>/dsr.py restore "<coded file>" --json` (with the same `--key` if any).
5. Report: the restored file (`output`, a neutral name without originals; don't open it), how
   many codes were restored (`restored`), and anything still flagged. Then ask "Next file?"
   with the remaining list.
6. If the user wants to restore text copied from a chat window, tell them to run this in their
   own terminal (it prints the real names, so don't run it yourself):
   `pbpaste | python3 <skill dir>/dsr.py restore - | pbcopy` (macOS) or save the text as `.txt` and restore the file.

## Other commands

- `python3 <skill dir>/dsr.py init <folder>` — create a project (dictionary in `.dsr/dictionary.xlsx`; the user edits it
  in Excel, you don't open it).
- `python3 <skill dir>/dsr.py scan "<file>" --json` — counts per category before sanitizing; `uncovered` counts words
  that start like a dictionary term but are no form of it (the words themselves only after consent).
  `--list` adds `items`, the final list (see step 8 of "Prepare the dictionary").
- `python3 <skill dir>/dsr.py sanitize "<file>" --json --confirmed <list_id>` — replaces the dictionary terms only; `--skip ID,…`,
  `--skip-categories CAT,…`, `--add ID,…|all`, `--add-categories CAT,…`, `--categories CAT,…`
  (only these) carry the user's answer to the final list.
- `python3 <skill dir>/dsr.py consent --status --json` — whether the agent may see names in this project.
- `python3 <skill dir>/dsr.py propose "<file>" --roots "R1,R2" --json` and `python3 <skill dir>/dsr.py dict apply '[…]' --json` (the table as the argument) — see
  "Prepare the dictionary" (both need consent).
- `python3 <skill dir>/dsr.py review "<output>" [--highlight] [--json]` — a sanitized output as plain
  text (codes as `[ORG]`) for the second opinion; refuses files that are not sanitized outputs.
- `python3 <skill dir>/dsr.py verify "<file>" --json` — leak check of any file.
- `python3 <skill dir>/dsr.py prompt ["<coded file>"]` — the instruction for the AI (Russian; `--en` for English).
- LLM variant suggestions for the dictionary are **off** unless the user asks. If they want your
  model to suggest variants, first say: "This sends your dictionary terms to <your model provider>.
  OK if you have an agreement with them, e.g. an NDA." Only after a clear yes run
  `python3 <skill dir>/dsr.py consent llm-variants --yes`, then `python3 <skill dir>/dsr.py variants-prompt`, answer its prompt with JSON
  `[{"term", "variant", "why"}]`, and run
  `python3 <skill dir>/dsr.py suggest "<file>" --variants '<that JSON>' --json`; show `would_replace` to the user and,
  after a yes, run it again with `--yes --confirmed <preview_id>`.

## Troubleshooting

| Symptom | What to do |
|---|---|
| "no --confirmed" / "the list changed" | Run `scan "<file>" --json --list`, show the full list, wait for the yes, pass its `list_id` as `--confirmed`. Never pass an id the user hasn't seen. |
| `LEAKS` / exit code 3 | The output is written but not clean. Tell the user how many leaks and where (`leak_locations`), suggest adding the missing spellings to the dictionary, then run `python3 <skill dir>/dsr.py sanitize` again. Don't share the file. |
| `suspicious_words` above 0 | Words that start like a dictionary term but are no form of it (an adjective such as `…ский`, a compound, an `@handle`). Not counted as leaks. Tell the user to check the places in `suspicious_locations` (the log lists the words); add them to the dictionary if they identify the company or person. |
| `errors` in the JSON, "password-protected or encrypted" | That file was skipped; the other files were processed. Ask the user to save it without a password and run again. |
| `unknown-code` flags on restore | The codes belong to another project or key. Ask for the right key file and pass `--key`. |
| Missing key file / "no vault" | Restore needs the key file (`<name> (sntzd).<ext>.key.xlsx` next to the sanitized file, or in `keys/` of a project). Ask the user where it is. |
| A command refused by the harness ("inline code", "not allowed", EPERM) | Don't rewrite it as a script or `python3 -c`. Use the form in this file: `python3 <path>` / `python3 -m …`, JSON as the argument or a `*.dsr.json` file in the temp folder. If that is refused too, show the user the command and the message and stop. |
| Generic-mode file on restore ("no codes found") | Generic mode can't be restored; tell the user. |
