const MIN_CHORD_GAP_PX = 5;
const FURIGANA_CONTENT_RE = /^[ぁ-んァ-ヶー0-9拍\s]+$/;

export function isBarOnlyBracket(chordName) {
  return /^\|+$/.test(chordName.trim());
}

/**
 * Parse a ChordWiki line into tokens:
 * - { type: "chord", value: "G#m7" }
 * - { type: "char", value: "あ" } (code point safe)
 * Bracket tokens containing only bar lines like [|] are kept as lyric characters.
 */
export function tokenizeChordWikiLine(line) {
  const tokens = [];
  const regex = /\[([^\]]+)\]/g;
  let lastIndex = 0;
  let match;
  let hasChord = false;

  const pushChars = (str) => {
    for (const ch of str) {
      tokens.push({ type: "char", value: ch });
    }
  };

  while ((match = regex.exec(line)) !== null) {
    if (match.index > lastIndex) {
      pushChars(line.slice(lastIndex, match.index));
    }
    const rawChord = match[1].trim();
    if (!rawChord) {
      lastIndex = regex.lastIndex;
      continue;
    }
    if (isBarOnlyBracket(rawChord)) {
      pushChars(rawChord);
    } else {
      hasChord = true;
      tokens.push({ type: "chord", value: rawChord });
    }
    lastIndex = regex.lastIndex;
  }

  if (lastIndex < line.length) {
    pushChars(line.slice(lastIndex));
  }

  return { tokens, hasChord };
}

/**
 * Build a flat stream of render units:
 * Each unit is either:
 * - { kind: "bar", char: "|", chords: [...] }
 * - { kind: "glyph", char: "あ", chords: [...], groupId, groupType: null | "word" | "furigana" | "rhythm" }
 * - { kind: "orphan-chord", char: "\u00a0", chords: [...], groupId, groupType }
 *
 * Notice: NEVER drops any lyric character (including l, I, |).
 */
export function buildRenderUnits(tokens) {
  const units = [];
  let pendingChords = [];

  for (const tok of tokens) {
    if (tok.type === "chord") {
      pendingChords.push(tok.value);
      continue;
    }
    const ch = tok.value;
    if (ch === "|") {
      // Bar line stays visually distinct as a divider; if a chord immediately precedes |,
      // anchor the chord onto the bar line without discarding either symbol.
      units.push({ kind: "bar", char: "|", chords: pendingChords });
      pendingChords = [];
    } else {
      units.push({ kind: "glyph", char: ch, chords: pendingChords, groupId: -1, groupType: null });
      pendingChords = [];
    }
  }

  if (pendingChords.length > 0) {
    units.push({ kind: "orphan-chord", char: "\u00a0", chords: pendingChords, groupId: -1, groupType: null });
  }

  // Mark short parenthesized furigana spans: (せ[G#m7]ま), (た[F#m7]いくつ), (2拍), etc.
  let nextGroupId = 1;
  for (let i = 0; i < units.length; i++) {
    if (units[i].kind !== "glyph" || units[i].char !== "(") continue;
    let closeIdx = -1;
    let inner = "";
    for (let j = i + 1; j < units.length; j++) {
      const u = units[j];
      if (u.kind !== "glyph") break;
      if (u.char === ")") {
        closeIdx = j;
        break;
      }
      if (u.char === "(") break;
      inner += u.char;
      if (inner.length > 10) break;
    }
    if (closeIdx > i + 1 && FURIGANA_CONTENT_RE.test(inner)) {
      const gid = nextGroupId++;
      for (let k = i; k <= closeIdx; k++) {
        units[k].groupId = gid;
        units[k].groupType = "furigana";
      }
      i = closeIdx;
    }
  }

  // Mark ASCII word runs (so English words like "remember", "shall", "wanna", "lalala" never split mid-word)
  const isWordChar = (ch) => /[A-Za-z0-9'’]/.test(ch);
  for (let i = 0; i < units.length; i++) {
    const u = units[i];
    if (u.kind !== "glyph" || u.groupType !== null || !isWordChar(u.char)) continue;
    let end = i;
    while (end + 1 < units.length) {
      const nxt = units[end + 1];
      if (nxt.kind === "glyph" && nxt.groupType === null && isWordChar(nxt.char)) {
        end++;
      } else if (
        nxt.kind === "glyph" &&
        nxt.groupType === null &&
        nxt.char === "-" &&
        end + 2 < units.length &&
        units[end + 2].kind === "glyph" &&
        units[end + 2].groupType === null &&
        isWordChar(units[end + 2].char)
      ) {
        // Keep hyphenated words like "well-known" together
        end += 2;
      } else {
        break;
      }
    }
    if (end > i) {
      const gid = nextGroupId++;
      for (let k = i; k <= end; k++) {
        units[k].groupId = gid;
        units[k].groupType = "word";
      }
    }
    i = end;
  }

  // Mark rhythm/beat notation runs (-, >) outside words and furigana
  const isRhythmChar = (ch) => ch === "-" || ch === ">";
  for (let i = 0; i < units.length; i++) {
    const u = units[i];
    if (u.kind !== "glyph" || u.groupType !== null || !isRhythmChar(u.char)) continue;
    let end = i;
    while (
      end + 1 < units.length &&
      units[end + 1].kind === "glyph" &&
      units[end + 1].groupType === null &&
      isRhythmChar(units[end + 1].char)
    ) {
      end++;
    }
    const len = end - i + 1;
    let hasGt = false;
    let hasChord = false;
    for (let k = i; k <= end; k++) {
      if (units[k].char === ">") hasGt = true;
      if (units[k].chords.length > 0) hasChord = true;
    }
    const prevIsBoundary = i === 0 || units[i - 1].kind === "bar" || /\s/.test(units[i - 1].char);
    const nextIsBoundary = end === units.length - 1 || units[end + 1].kind === "bar" || /\s/.test(units[end + 1].char);
    const isRhythm = len >= 2 || hasGt || hasChord || prevIsBoundary || nextIsBoundary;
    if (isRhythm) {
      const gid = nextGroupId++;
      for (let k = i; k <= end; k++) {
        units[k].groupId = gid;
        units[k].groupType = "rhythm";
      }
    }
    i = end;
  }

  return units;
}

function appendUnitEl(parent, unit) {
  const hasChords = unit.chords && unit.chords.length > 0;
  if (!hasChords) {
    if (unit.kind === "bar") {
      const bar = document.createElement("span");
      bar.className = "bar-line";
      bar.textContent = "|";
      parent.appendChild(bar);
    } else {
      parent.appendChild(document.createTextNode(unit.char));
    }
    return;
  }

  // Multiple consecutive chords (rare) join cleanly with a space on the tag
  const chordLabel = unit.chords.join(" ");
  const anchor = document.createElement("span");
  anchor.className = unit.kind === "orphan-chord" ? "chord-anchor empty-anchor" : "chord-anchor";

  const tag = document.createElement("span");
  tag.className = "chord-tag";
  tag.textContent = chordLabel;
  anchor.appendChild(tag);

  if (unit.kind === "bar") {
    const bar = document.createElement("span");
    bar.className = "bar-line";
    bar.textContent = "|";
    anchor.appendChild(bar);
  } else {
    anchor.appendChild(document.createTextNode(unit.char));
  }

  parent.appendChild(anchor);
}

function renderChordWikiLine(line) {
  const { tokens, hasChord } = tokenizeChordWikiLine(line);
  const units = buildRenderUnits(tokens);

  const container = document.createElement("div");
  container.className = hasChord ? "lyric-line inline-chord-line" : "lyric-line plain-line";

  let i = 0;
  while (i < units.length) {
    const u = units[i];
    if (u.groupId > 0) {
      const gid = u.groupId;
      const wrapper = document.createElement("span");
      if (u.groupType === "furigana") {
        wrapper.className = "furigana";
      } else if (u.groupType === "word") {
        wrapper.className = "nobreak";
      } else if (u.groupType === "rhythm") {
        wrapper.className = "rhythm-mark";
      }
      while (i < units.length && units[i].groupId === gid) {
        appendUnitEl(wrapper, units[i]);
        i++;
      }
      container.appendChild(wrapper);
    } else {
      appendUnitEl(container, u);
      i++;
    }
  }

  return container;
}

/**
 * Resolve horizontal collisions between consecutive chord tags on the same visual line
 * by adding the minimal margin-left needed ONLY where two chord labels would touch/overlap.
 * Words and Japanese phrases stay completely intact everywhere else.
 */
export function resolveChordCollisions(rootEl) {
  if (!rootEl) return;
  const lines = rootEl.querySelectorAll(".lyric-line.inline-chord-line");
  for (const line of lines) {
    const anchors = line.querySelectorAll(".chord-anchor");
    if (anchors.length === 0) continue;

    for (const anchor of anchors) {
      anchor.style.marginLeft = "";
    }
    if (anchors.length < 2) continue;

    // Skip lines that are hidden (0 rect)
    const lineRect = line.getBoundingClientRect();
    if (lineRect.width <= 0) continue;

    let prevTagRect = null;
    for (const anchor of anchors) {
      const tag = anchor.querySelector(".chord-tag");
      if (!tag) continue;
      let tagRect = tag.getBoundingClientRect();
      if (tagRect.width <= 0) continue;

      if (prevTagRect && Math.abs(tagRect.top - prevTagRect.top) < 12) {
        const needed = prevTagRect.right + MIN_CHORD_GAP_PX - tagRect.left;
        if (needed > 0.5) {
          const prevTop = tagRect.top;
          anchor.style.marginLeft = `${Math.ceil(needed)}px`;
          tagRect = tag.getBoundingClientRect();
          // If adding margin pushed this anchor onto a new visual line, clear the stray indent
          if (Math.abs(tagRect.top - prevTop) >= 12) {
            anchor.style.marginLeft = "";
            tagRect = tag.getBoundingClientRect();
          }
        }
      }
      prevTagRect = tagRect;
    }
  }
}

export function renderChordLyrics(body, targetEl) {
  targetEl.innerHTML = "";
  const normalized = String(body || "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n");

  if (!normalized.trim()) {
    const empty = document.createElement("div");
    empty.className = "empty-lyrics-hint";
    empty.textContent = "「編集」をタップして ChordWiki 形式の歌詞・コードを入力してください";
    targetEl.appendChild(empty);
    return;
  }

  const lines = normalized.split("\n");
  let currentContainer = targetEl;

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      const blank = document.createElement("div");
      blank.className = "lyric-line blank";
      currentContainer.appendChild(blank);
      continue;
    }

    if (/^\{(title|t|subtitle|st|artist):/i.test(trimmed)) {
      continue;
    }

    if (/^\{(?:soc|start_of_chorus)\}$/i.test(trimmed)) {
      const chorus = document.createElement("div");
      chorus.className = "chorus-block";
      targetEl.appendChild(chorus);
      currentContainer = chorus;
      continue;
    }

    if (/^\{(?:eoc|end_of_chorus)\}$/i.test(trimmed)) {
      currentContainer = targetEl;
      continue;
    }

    const commentMatch = trimmed.match(/^\{(?:comment|c|ci|comment_italic):\s*(.+?)\}$/i);
    if (commentMatch || trimmed.startsWith("#")) {
      const isItalic = Boolean(commentMatch && /^\{(?:ci|comment_italic):/i.test(trimmed));
      const wrap = document.createElement("div");
      wrap.className = "comment-wrap";
      const el = document.createElement("div");
      el.className = isItalic ? "lyric-line comment italic" : "lyric-line comment";
      el.textContent = commentMatch ? commentMatch[1] : trimmed.replace(/^#+\s*/, "");
      wrap.appendChild(el);
      currentContainer.appendChild(wrap);
      continue;
    }

    currentContainer.appendChild(renderChordWikiLine(rawLine));
  }

  resolveChordCollisions(targetEl);
}
