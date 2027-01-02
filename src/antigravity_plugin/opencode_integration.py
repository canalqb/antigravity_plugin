"""Integracao do OpenCode (~/.config/opencode/opencode.jsonc) ao gateway local.

- Valida e corrige o JSONC (comentarios // e /* */ e virgulas finais sao aceitos;
  BOM, virgulas duplicadas/sobrando e virgulas ausentes sao corrigidos sem perder
  comentarios nem formatacao).
- Grava (ou atualiza) dentro de "provider" o provedor "antigravity-canalqb",
  apontando para o gateway OpenAI-compativel local, com os modelos liberados na
  aba "Modelos no Antigravity". Os provedores e modelos originais do OpenCode
  (nvidia, ollama-local, ollama, nvidia-nim etc.), bem como futuros provedores
  criados pelo proprio usuario, sao preservados; nenhum outro provedor e
  adicionado automaticamente alem de "antigravity-canalqb".
"""
from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from . import providers, proxy_manager

PROVIDER_ID = "antigravity-canalqb"
PROVIDER_NAME = "Antigravity CanalQb (gateway local)"
PLACEHOLDER_KEY = "antigravity-local"
NPM_PACKAGE = "@ai-sdk/openai-compatible"
V2_PACKAGE = "@opencode/ai/providers/openai-compatible"
PROVIDER_TIMEOUTS = (
    ("timeout", 1800000),
    ("chunkTimeout", 1200000),
    ("headerTimeout", 600000),
)

_NUMBER_RE = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_LITERALS = ("true", "false", "null")


class JSONCError(ValueError):
    """Erro de sintaxe/estrutura no arquivo JSONC."""

    def __init__(self, message: str, text: str, pos: int):
        pos = max(0, min(int(pos), len(text)))
        self.pos = pos
        self.line = text.count("\n", 0, pos) + 1
        self.column = pos - (text.rfind("\n", 0, pos) + 1) + 1
        super().__init__("%s (linha %d, coluna %d)" % (message, self.line, self.column))


# ---------------------------------------------------------------------------
# JSONC: leitura, validacao e correcao preservando comentarios
# ---------------------------------------------------------------------------
def _skip_ws_and_comments(text: str, i: int) -> int:
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            if j < 0:
                raise JSONCError("comentario /* sem fechamento", text, i)
            i = j + 2
            continue
        break
    return i


def iter_tokens(text: str):
    """Gera (tipo, inicio, fim) dos tokens significativos, ignorando comentarios/espacos."""
    i = 0
    n = len(text)
    while True:
        i = _skip_ws_and_comments(text, i)
        if i >= n:
            return
        c = text[i]
        if c in "{}[]:,":
            yield (c, i, i + 1)
            i += 1
            continue
        if c == '"':
            j = i + 1
            while j < n:
                ch = text[j]
                if ch == "\\":
                    j += 2
                    continue
                if ch == '"':
                    break
                if ch == "\n":
                    raise JSONCError("texto entre aspas sem fechamento", text, i)
                j += 1
            if j >= n:
                raise JSONCError("texto entre aspas sem fechamento", text, i)
            yield ("string", i, j + 1)
            i = j + 1
            continue
        if c == "-" or c.isdigit():
            m = _NUMBER_RE.match(text, i)
            if m and m.end() > i:
                yield ("number", i, m.end())
                i = m.end()
                continue
        for lit in _LITERALS:
            if text.startswith(lit, i):
                yield ("literal", i, i + len(lit))
                i += len(lit)
                break
        else:
            raise JSONCError("caractere inesperado %r" % c, text, i)


def _open_container(kind: str, start: int) -> dict[str, Any]:
    return {"kind": "object" if kind == "{" else "array",
            "state": "expect_key" if kind == "{" else "expect_value",
            "open": start}


def repair_jsonc(text: str) -> tuple[str, list[str]]:
    """Corrige erros seguros de JSONC e devolve (texto_corrigido, lista_de_correcoes).

    Aceita comentarios e virgulas finais (JSONC). Corrige BOM, virgulas duplicadas,
    virgulas sobrando logo apos '{' / '[' / ':' e virgulas ausentes entre membros.
    Levanta JSONCError quando nao ha correcao segura.
    """
    fixes: list[str] = []
    if text.startswith("\ufeff"):
        text = text[1:]
        fixes.append("BOM removido")
    if "\ufeff" in text:
        text = text.replace("\ufeff", "")
        fixes.append("caractere BOM removido")
    tokens = list(iter_tokens(text))
    if not tokens:
        raise JSONCError("arquivo vazio", text, 0)

    deletions: list[tuple[int, int]] = []
    insertions: list[int] = []
    stack: list[dict[str, Any]] = []
    root_done = False
    prev_end = 0

    def line(pos: int) -> int:
        return text.count("\n", 0, pos) + 1

    for kind, start, end in tokens:
        if not stack:
            if root_done:
                raise JSONCError("conteudo extra depois do valor principal", text, start)
            if kind in ("{", "["):
                stack.append(_open_container(kind, start))
            elif kind in ("string", "number", "literal"):
                root_done = True
            elif kind == ",":
                deletions.append((start, end))
                fixes.append("virgula extra removida (linha %d)" % line(start))
            else:
                raise JSONCError("valor inesperado %r" % kind, text, start)
            prev_end = end
            continue

        top = stack[-1]
        if top["kind"] == "object":
            state = top["state"]
            if state == "expect_key":
                if kind == "}":
                    stack.pop()
                elif kind == "string":
                    top["state"] = "expect_colon"
                elif kind == ",":
                    deletions.append((start, end))
                    fixes.append("virgula sobrando removida (linha %d)" % line(start))
                else:
                    raise JSONCError("esperado nome de campo entre aspas", text, start)
            elif state == "expect_colon":
                if kind == ":":
                    top["state"] = "expect_value"
                else:
                    raise JSONCError("esperado ':' depois do nome do campo", text, start)
            elif state == "expect_value":
                if kind in ("string", "number", "literal"):
                    top["state"] = "after_value"
                elif kind in ("{", "["):
                    top["state"] = "after_value"
                    stack.append(_open_container(kind, start))
                elif kind == ",":
                    deletions.append((start, end))
                    fixes.append("virgula sobrando removida (linha %d)" % line(start))
                else:
                    raise JSONCError("esperado um valor para o campo", text, start)
            else:  # after_value
                if kind == ",":
                    top["state"] = "expect_key"
                elif kind == "}":
                    stack.pop()
                elif kind == "string":
                    insertions.append(prev_end)
                    fixes.append("virgula ausente inserida (linha %d)" % line(prev_end))
                    top["state"] = "expect_colon"
                else:
                    raise JSONCError("esperado ',' ou '}'", text, start)
        else:
            state = top["state"]
            if state == "expect_value":
                if kind == "]":
                    stack.pop()
                elif kind in ("string", "number", "literal"):
                    top["state"] = "after_value"
                elif kind in ("{", "["):
                    top["state"] = "after_value"
                    stack.append(_open_container(kind, start))
                elif kind == ",":
                    deletions.append((start, end))
                    fixes.append("virgula sobrando removida (linha %d)" % line(start))
                else:
                    raise JSONCError("esperado valor ou ']'", text, start)
            else:  # after_value
                if kind == ",":
                    top["state"] = "expect_value"
                elif kind == "]":
                    stack.pop()
                elif kind in ("string", "number", "literal", "{", "["):
                    insertions.append(prev_end)
                    fixes.append("virgula ausente inserida (linha %d)" % line(prev_end))
                    if kind in ("{", "["):
                        stack.append(_open_container(kind, start))
                else:
                    raise JSONCError("esperado ',' ou ']'", text, start)
        prev_end = end
        if not stack:
            root_done = True

    if stack:
        raise JSONCError("faltou fechar '%s'" % ("}" if stack[-1]["kind"] == "object" else "]"),
                         text, len(text))
    if not root_done:
        raise JSONCError("arquivo incompleto", text, len(text))
    if not deletions and not insertions:
        return text, fixes

    edits: list[tuple[int, int, str]] = [(s, e, "") for s, e in deletions]
    edits += [(p, p, ",") for p in insertions]
    edits.sort(key=lambda x: (x[0], x[1]))
    out: list[str] = []
    last = 0
    for s, e, rep in edits:
        if s < last:
            continue
        out.append(text[last:s])
        out.append(rep)
        last = e
    out.append(text[last:])
    return "".join(out), fixes


def jsonc_to_json(text: str) -> str:
    """Converte JSONC em JSON estrito: remove comentarios e virgulas finais."""
    tokens = list(iter_tokens(text))
    parts: list[str] = []
    for idx, (kind, s, e) in enumerate(tokens):
        if kind == ",":
            nxt = tokens[idx + 1][0] if idx + 1 < len(tokens) else ""
            if nxt in ("}", "]"):
                continue
        parts.append(text[s:e])
    return "".join(parts)


def parse_jsonc(text: str) -> Any:
    """Interpreta o JSONC corrigindo antes os erros seguros."""
    fixed, _ = repair_jsonc(text)
    strict = jsonc_to_json(fixed)
    try:
        return json.loads(strict)
    except ValueError as exc:
        raise JSONCError("JSONC invalido: %s" % exc, fixed, 0)


# ---------------------------------------------------------------------------
# Caminho e estado do OpenCode
# ---------------------------------------------------------------------------
def config_path() -> Path:
    """Caminho do opencode.jsonc (respeita OPENCODE_CONFIG e XDG_CONFIG_HOME)."""
    override = os.environ.get("ANTIGRAVITY_OPENCODE_CONFIG", "").strip()
    if override:
        return Path(override)
    env_cfg = os.environ.get("OPENCODE_CONFIG", "").strip()
    if env_cfg:
        return Path(os.path.expandvars(os.path.expanduser(env_cfg)))
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else Path(os.path.expanduser("~")) / ".config"
    for name in ("opencode.jsonc", "opencode.json"):
        candidate = base / "opencode" / name
        if candidate.is_file():
            return candidate
    return base / "opencode" / "opencode.jsonc"


def detected() -> bool:
    try:
        return config_path().is_file()
    except OSError:
        return False


def gateway_base_url() -> str:
    try:
        port = int(proxy_manager.get_web_port())
    except Exception:
        port = 50998
    return "http://127.0.0.1:%d/v1" % port


# Nomes externos que identificam claramente modelos nao-chat (geracao de
# imagem/video/audio, embeddings, rerank, OCR, guardas de seguranca, TTS etc.)
# que nao devem ser expostos ao OpenCode como modelos de conversa.
_NON_CHAT_NAME_HINTS = (
    # Embeddings, rerank, OCR, guardas, transcricao e sintese de voz
    "embed", "rerank", "-tts", "/tts", "tts-", "whisper", "transcribe-",
    "-transcribe", "speech-to-", "text-to-speech", "voice-clone", "voicemail",
    "voice", "audio", "sound", "music", "lyrics", "song",
    "ocr", "guard", "safeguard", "nemoguard", "topic-control", "elevenlabs/",
    # Geracao/edicao de imagem e video (nao sao modelos de conversa)
    "image", "text-to-image", "image-generation", "dall-e", "midjourney",
    "stable-diffusion", "flux-", "flux/", "seedream", "-kling", "/kling",
    "klingai/", "veo", "pixverse", "wan-", "wan2.", "happywan", "happyhorse",
    "seedance", "sora", "runway", "luma", "heygen", "magic/video",
    "video-to-video", "t2i-", "t2v-", "i2v-", "r2v-", "animate-", "vace-",
    "live2d", "motion-control", "motion_control", "upscale", "inpaint",
    "outpaint", "inpainting", "outpainting", "lip-sync", "face-swap",
    "faceswap", "background-remov", "remove-bg", "removebg", "-3d", "/3d",
    "mesh-", "nano-banana", "image-to-image", "edit-image", "image-edit",
    "grok-imagine-image", "minimax/h3-image", "muse-image", "mai-image",
    # Variantes de API em lote (batch) nao atendem /v1/chat/completions interativo
    "-batch", ":batch", "/batch",
)


def _is_chat_model(m: dict) -> bool:
    """Descarta modelos que nao funcionam como chat de texto via /v1/chat/completions."""
    caps = {str(c).lower() for c in (m.get("capabilities") or [])}
    if caps & {"embedding", "rerank", "media"}:
        return False
    if "audio" in caps or "video" in caps:
        return False
    ext = str(m.get("external_model_id") or "").lower()
    return not any(h in ext for h in _NON_CHAT_NAME_HINTS)


def selected_gateway_models() -> list[dict]:
    """Modelos liberados em 'Modelos no Antigravity' que existem no gateway.

    So modelos de chat de texto sao selecionados: embeddings, rerankers,
    geracao de imagem/video/audio, OCR e guardas de seguranca ficam de fora,
    pois nao pertencem a um seletor de modelo de conversa do OpenCode.
    """
    gateway = {m["id"]: m for m in providers.list_gateway_models()}
    state = providers.list_antigravity_models_state()
    selected: list[dict] = []
    seen: set[str] = set()
    for item in state.get("models") or []:
        if not item.get("effective_in_antigravity") or not item.get("chat_compatible"):
            continue
        gm = gateway.get(item.get("id"))
        if not gm:
            continue
        if not _is_chat_model(gm):
            continue
        ext = str(gm.get("external_model_id") or "").strip()
        if not ext or ext in seen:
            continue
        seen.add(ext)
        selected.append(gm)
    selected.sort(key=lambda m: (
        str(m.get("external_model_id") or "").casefold(),
        str(m.get("external_model_id") or ""),
        str(m.get("display_name") or "").casefold(),
    ))
    return selected


def _model_entry(m: dict) -> dict:
    caps = [str(c).lower() for c in (m.get("capabilities") or [])]
    try:
        ctx = int(m.get("context_window") or 0)
    except (TypeError, ValueError):
        ctx = 0
    if ctx <= 0:
        ctx = 131072
    try:
        out_lim = int(m.get("output_limit") or 0)
    except (TypeError, ValueError):
        out_lim = 0
    if out_lim <= 0:
        out_lim = min(32768, max(1024, ctx // 4))
    if out_lim >= ctx:
        out_lim = max(1, ctx - 1)
    entry = {
        "name": str(m.get("display_name") or m.get("external_model_id") or ""),
        "limit": {"context": ctx, "output": out_lim},
        "reasoning": bool("reasoning" in caps or "thinking" in caps),
        "tool_call": True,
    }
    if "vision" in caps or "image" in caps:
        entry["attachment"] = True
    return entry


# ---------------------------------------------------------------------------
# Injecao do provedor gerenciado dentro de "provider"
# ---------------------------------------------------------------------------
def _value_end_index(tokens: list[tuple[str, int, int]], text: str, start: int) -> int:
    kind = tokens[start][0]
    if kind in ("string", "number", "literal"):
        return start
    if kind not in ("{", "["):
        raise JSONCError("valor invalido", text, tokens[start][1])
    depth = 0
    for j in range(start, len(tokens)):
        k = tokens[j][0]
        if k in ("{", "["):
            depth += 1
        elif k in ("}", "]"):
            depth -= 1
            if depth == 0:
                return j
    raise JSONCError("valor sem fechamento", text, tokens[start][1])


def _object_children(tokens: list[tuple[str, int, int]], text: str,
                     open_idx: int) -> list[tuple[str, int, int, int]]:
    """Membros diretos de um objeto: (chave, idx_chave, idx_inicio_valor, idx_fim_valor)."""
    children: list[tuple[str, int, int, int]] = []
    i = open_idx + 1
    n = len(tokens)
    while i < n:
        kind = tokens[i][0]
        if kind == "}":
            break
        if kind == ",":
            i += 1
            continue
        if kind != "string":
            raise JSONCError("estrutura inesperada no objeto", text, tokens[i][1])
        if i + 1 >= n or tokens[i + 1][0] != ":":
            raise JSONCError("esperado ':' depois do nome do campo", text, tokens[i][1])
        key = json.loads(text[tokens[i][1]:tokens[i][2]])
        vstart = i + 2
        if vstart >= n:
            raise JSONCError("campo sem valor", text, tokens[i][1])
        vend = _value_end_index(tokens, text, vstart)
        children.append((key, i, vstart, vend))
        i = vend + 1
    return children


def _model_variants(m: dict) -> list[tuple[str, dict]]:
    """Entradas do OpenCode para um modelo: original + variante thinking=disabled se raciocina."""
    ext = str(m.get("external_model_id") or "")
    entry = _model_entry(m)
    variants = [(ext, entry)]
    if entry["reasoning"] and not ext.endswith(providers.THINKING_DISABLED_SUFFIX):
        disabled = dict(entry)
        disabled["name"] = str(entry["name"]) + " (thinking=disabled)"
        disabled["reasoning"] = False
        variants.append((ext + providers.THINKING_DISABLED_SUFFIX, disabled))
    return variants


def _render_provider_block(models: list[dict], base_url: str, indent: str, eol: str) -> str:
    ind = indent
    i1 = ind + "  "
    i2 = i1 + "  "
    i3 = i2 + "  "
    entries: dict[str, dict] = {}
    for m in models:
        for key, entry in _model_variants(m):
            if key not in entries:
                entries[key] = entry
    ordered = sorted(entries.items(), key=lambda kv: (kv[0].casefold(), kv[0]))
    lines = [
        ind + '"%s": {' % PROVIDER_ID,
        i1 + '"npm": %s,' % json.dumps(NPM_PACKAGE),
        i1 + '"name": %s,' % json.dumps(PROVIDER_NAME, ensure_ascii=False),
        i1 + '"options": {',
        i2 + '"baseURL": %s,' % json.dumps(base_url),
        i2 + '"apiKey": %s,' % json.dumps(PLACEHOLDER_KEY),
    ]
    for idx, (name, value) in enumerate(PROVIDER_TIMEOUTS):
        comma = "," if idx < len(PROVIDER_TIMEOUTS) - 1 else ""
        lines.append(i2 + "%s: %d%s" % (json.dumps(name), value, comma))
    lines.append(i1 + "},")
    if not ordered:
        lines.append(i1 + '"models": {}')
    else:
        lines.append(i1 + '"models": {')
        for idx, (key, entry) in enumerate(ordered):
            com = "," if idx < len(ordered) - 1 else ""
            lines.append(i2 + "%s: {" % json.dumps(key, ensure_ascii=False))
            fields = [
                '"name": %s' % json.dumps(entry["name"], ensure_ascii=False),
                '"limit": { "context": %d, "output": %d }' % (entry["limit"]["context"], entry["limit"]["output"]),
                '"reasoning": %s' % ("true" if entry["reasoning"] else "false"),
                '"tool_call": %s' % ("true" if entry["tool_call"] else "false"),
            ]
            if entry.get("attachment"):
                fields.append('"attachment": true')
            for fi, field in enumerate(fields):
                lines.append(i3 + field + ("," if fi < len(fields) - 1 else ""))
            lines.append(i2 + "}" + com)
        lines.append(i1 + "}")
    lines.append(ind + "}")
    return eol.join(lines)


def _apply_text_edits(text: str, edits: list[tuple[int, int, str]]) -> str:
    edits = sorted(edits, key=lambda e: (e[0], e[1]))
    out: list[str] = []
    last = 0
    for start, end, rep in edits:
        if start < last:
            continue
        out.append(text[last:start])
        out.append(rep)
        last = end
    out.append(text[last:])
    return "".join(out)


def _insert_member_edits(text: str, tokens: list[tuple[str, int, int]], open_idx: int,
                         close_idx: int, member_text: str, eol: str) -> list[tuple[int, int, str]]:
    """Edicoes para inserir member_text como ultimo membro de um objeto { ... }."""
    edits: list[tuple[int, int, str]] = []
    if close_idx > open_idx + 1:  # objeto ja tem membros
        last_idx = close_idx - 1
        if tokens[last_idx][0] != ",":
            edits.append((tokens[last_idx][2], tokens[last_idx][2], ","))
    close_pos = tokens[close_idx][1]
    line_start_pos = text.rfind("\n", 0, close_pos) + 1
    if text[line_start_pos:close_pos].strip() == "":  # '}' em linha propria
        sep = "" if (line_start_pos == 0 or text[line_start_pos - 1] == "\n") else eol
        edits.append((line_start_pos, line_start_pos, sep + member_text + eol))
    else:  # '}' na mesma linha do conteudo (ou objeto vazio em uma linha)
        edits.append((close_pos, close_pos, eol + member_text + eol))
    return edits


def _render_provider_v2_block(models: list[dict], base_url: str, indent: str, eol: str) -> str:
    """Renderiza o provedor no formato OpenCode v2 (providers + discovery)."""
    ind = indent
    i1 = ind + "  "
    i2 = i1 + "  "
    i3 = i2 + "  "
    entries: dict[str, dict] = {}
    for m in models:
        for key, entry in _model_variants(m):
            if key not in entries:
                entries[key] = entry
    ordered = sorted(entries.items(), key=lambda kv: (kv[0].casefold(), kv[0]))
    lines = [
        ind + '"%s": {' % PROVIDER_ID,
        i1 + '"package": %s,' % json.dumps(V2_PACKAGE),
        i1 + '"name": %s,' % json.dumps(PROVIDER_NAME, ensure_ascii=False),
        i1 + '"options": {',
        i2 + '"baseURL": %s,' % json.dumps(base_url),
        i2 + '"apiKey": %s,' % json.dumps(PLACEHOLDER_KEY),
    ]
    for idx, (name, value) in enumerate(PROVIDER_TIMEOUTS):
        comma = "," if idx < len(PROVIDER_TIMEOUTS) - 1 else ""
        lines.append(i2 + "%s: %d%s" % (json.dumps(name), value, comma))
    lines.append(i1 + "},")
    lines.append(i1 + '"discovery": { "format": "openai" },')
    if not ordered:
        lines.append(i1 + '"models": {}')
    else:
        lines.append(i1 + '"models": {')
        for idx, (key, entry) in enumerate(ordered):
            com = "," if idx < len(ordered) - 1 else ""
            lines.append(i2 + "%s: {" % json.dumps(key, ensure_ascii=False))
            fields = [
                '"name": %s' % json.dumps(entry["name"], ensure_ascii=False),
                '"limit": { "context": %d, "output": %d }' % (entry["limit"]["context"], entry["limit"]["output"]),
                '"reasoning": %s' % ("true" if entry["reasoning"] else "false"),
                '"tool_call": %s' % ("true" if entry["tool_call"] else "false"),
            ]
            if entry.get("attachment"):
                fields.append('"attachment": true')
            for fi, field in enumerate(fields):
                lines.append(i3 + field + ("," if fi < len(fields) - 1 else ""))
            lines.append(i2 + "}" + com)
        lines.append(i1 + "}")
    lines.append(ind + "}")
    return eol.join(lines)


def _apply_managed_provider(text: str, models: list[dict], base_url: str) -> tuple[str, bool]:
    """Insere/atualiza o provedor gerenciado preservando o restante do arquivo (v1 e v2)."""
    eol = "\r\n" if "\r\n" in text else "\n"
    tokens = list(iter_tokens(text))
    if not tokens or tokens[0][0] != "{" or tokens[-1][0] != "}":
        raise JSONCError("a raiz do arquivo precisa ser um objeto { ... }", text, 0)

    def line_start(pos: int) -> int:
        return text.rfind("\n", 0, pos) + 1

    def indent_of(pos: int) -> str:
        ls = line_start(pos)
        prefix = text[ls:pos]
        return prefix if prefix.strip() == "" else ""

    root_children = _object_children(tokens, text, 0)
    provider_v1 = next((c for c in root_children if c[0] == "provider"), None)
    providers_v2 = next((c for c in root_children if c[0] == "providers"), None)
    use_v2 = providers_v2 is not None and provider_v1 is None
    target_key = "providers" if use_v2 else "provider"
    provider = providers_v2 if use_v2 else provider_v1
    render_fn = _render_provider_v2_block if use_v2 else _render_provider_block
    edits: list[tuple[int, int, str]] = []
    old_block = ""

    if provider is not None:
        _, p_key_idx, p_val_start, p_val_end = provider
        if tokens[p_val_start][0] != "{":
            raise JSONCError('o campo "%s" precisa ser um objeto { ... }' % target_key,
                             text, tokens[p_val_start][1])
        children = _object_children(tokens, text, p_val_start)
        child_indent = indent_of(tokens[children[0][1]][1]) if children else ""
        if not child_indent:
            child_indent = indent_of(tokens[p_key_idx][1]) + "  "
        managed = next((c for c in children if c[0] == PROVIDER_ID), None)
        if managed is not None:
            m_key_pos = tokens[managed[1]][1]
            m_val_end = tokens[managed[3]][2]
            span_start = line_start(m_key_pos) if indent_of(m_key_pos) else m_key_pos
            block = render_fn(models, base_url, child_indent, eol)
            old_block = text[span_start:m_val_end]
            if old_block == block:
                return text, False
            edits.append((span_start, m_val_end, block))
        else:
            if not models and not use_v2:
                return text, False
            block = render_fn(models, base_url, child_indent, eol)
            edits.extend(_insert_member_edits(text, tokens, p_val_start, p_val_end, block, eol))
    else:
        if not models:
            return text, False
        root_indent = indent_of(tokens[root_children[0][1]][1]) if root_children else ""
        child_indent = root_indent + "  " if root_indent else "  "
        block = render_fn(models, base_url, child_indent + "  ", eol)
        provider_text = eol.join([
            child_indent + '"%s": {' % target_key,
            block,
            child_indent + "}",
        ])
        edits.extend(_insert_member_edits(text, tokens, 0, len(tokens) - 1, provider_text, eol))

    new_text = _apply_text_edits(text, edits)
    data = parse_jsonc(new_text)
    container = (data.get(target_key) or {}) if isinstance(data, dict) else {}
    if not isinstance(data, dict) or not isinstance(container.get(PROVIDER_ID), dict):
        raise JSONCError("nao foi possivel gravar o provedor %s" % PROVIDER_ID, new_text, 0)
    return new_text, True


# ---------------------------------------------------------------------------
# Estado e sincronizacao
# ---------------------------------------------------------------------------
def _sort_object_members(text: str, tokens: list[tuple[str, int, int]],
                         open_idx: int, close_idx: int,
                         sort_key) -> tuple[str, bool]:
    """Reordena membros diretos de um objeto JSONC mantendo comentarios junto ao membro.

    A trivia (espacos/comentarios) entre o membro anterior e a chave acompanha o
    membro seguinte. Devolve (texto, alterado).
    """
    children = _object_children(tokens, text, open_idx)
    if len(children) < 2:
        return text, False
    open_pos = tokens[open_idx][1]
    close_pos = tokens[close_idx][1]
    chunks: list[tuple[str, str]] = []
    prev_vend_idx: int | None = None
    prev_value_end = 0
    for key, kidx, _vs, vend in children:
        key_pos = tokens[kidx][1]
        value_end = tokens[vend][2]
        if prev_vend_idx is None:
            lead_start = open_pos + 1
        else:
            after = tokens[prev_vend_idx + 1]
            lead_start = after[2] if after[0] == "," else prev_value_end
        chunks.append((key, text[lead_start:key_pos] + text[key_pos:value_end]))
        prev_vend_idx = vend
        prev_value_end = value_end
    after_last = tokens[children[-1][3] + 1]
    trailing_comma = after_last[0] == ","
    tail_start = after_last[2] if trailing_comma else tokens[children[-1][3]][2]
    tail = text[tail_start:close_pos]
    ordered = sorted(chunks, key=lambda item: sort_key(item[0]))
    if [k for k, _ in ordered] == [k for k, _ in chunks]:
        return text, False
    body = ",".join(chunk for _, chunk in ordered)
    if trailing_comma:
        body += ","
    new_text = text[:open_pos + 1] + body + tail + text[close_pos:]
    return new_text, new_text != text


def _sort_provider_keys(text: str) -> tuple[str, bool]:
    """Ordena alfabeticamente as chaves do objeto 'provider' ou 'providers' do opencode.jsonc."""
    tokens = list(iter_tokens(text))
    root_children = _object_children(tokens, text, 0)
    provider = next((c for c in root_children if c[0] == "provider"), None)
    if provider is None:
        provider = next((c for c in root_children if c[0] == "providers"), None)
    if provider is None or tokens[provider[2]][0] != "{":
        return text, False
    new_text, changed = _sort_object_members(
        text, tokens, provider[2], provider[3],
        lambda name: (name.casefold(), name))
    if changed:
        parse_jsonc(new_text)
    return new_text, changed


def _inspect(text: str) -> dict:
    info: dict[str, Any] = {"valid": True, "fixes_needed": 0, "integrated": False,
                            "models_in_block": 0, "base_url": "", "error": "",
                            "schema_version": "v1", "discovery": False}
    repaired, fixes = repair_jsonc(text)
    info["fixes_needed"] = len(fixes)
    data = parse_jsonc(repaired)
    if not isinstance(data, dict):
        return info
    prov_v1 = data.get("provider") if isinstance(data.get("provider"), dict) else None
    prov_v2 = data.get("providers") if isinstance(data.get("providers"), dict) else None
    if prov_v2 is not None and prov_v1 is None:
        info["schema_version"] = "v2"
        provider = prov_v2.get(PROVIDER_ID)
    else:
        info["schema_version"] = "v1"
        provider = (prov_v1 or {}).get(PROVIDER_ID)
        if not isinstance(provider, dict) and isinstance(prov_v2, dict) and isinstance(prov_v2.get(PROVIDER_ID), dict):
            info["schema_version"] = "v2"
            provider = prov_v2.get(PROVIDER_ID)
    if isinstance(provider, dict):
        info["integrated"] = True
        models = provider.get("models") if isinstance(provider.get("models"), dict) else {}
        info["models_in_block"] = len(models)
        options = provider.get("options") if isinstance(provider.get("options"), dict) else {}
        info["base_url"] = str(options.get("baseURL") or "")
        info["discovery"] = isinstance(provider.get("discovery"), dict)
    return info


def state() -> dict:
    """Estado do OpenCode para a interface (detectado, valido, integrado, modelos)."""
    path = config_path()
    out: dict[str, Any] = {
        "detected": path.is_file(), "config_path": str(path), "provider_id": PROVIDER_ID,
        "gateway_base_url": gateway_base_url(), "integrated": False, "valid": None,
        "fixes_needed": 0, "models_in_block": 0, "base_url": "", "error": "",
    }
    if not out["detected"]:
        return out
    try:
        text = path.read_text(encoding="utf-8")
        out.update(_inspect(text))
    except JSONCError as exc:
        out.update({"valid": False, "error": str(exc)})
    except Exception as exc:
        out.update({"valid": False, "error": type(exc).__name__})
    return out


def is_integrated() -> bool:
    try:
        return bool(state().get("integrated"))
    except Exception:
        return False


def sync_from_antigravity(repair_only: bool = False, origin: str = "sync") -> dict:
    """Valida/corrige o opencode.jsonc e grava os modelos liberados no Antigravity.

    - repair_only=True: apenas corrige a sintaxe (sem mexer em modelos/provedores).
    - repair_only=False: corrige a sintaxe e insere/atualiza o provedor
      "antigravity-canalqb" com os modelos liberados na aba "Modelos no Antigravity".
    Nunca grava um arquivo invalido; cria backup .bak-AAAAMMDD-HHMMSS antes de alterar.
    """
    path = config_path()
    result: dict[str, Any] = {
        "ok": True, "skipped": False, "changed": False, "config_path": str(path),
        "provider_id": PROVIDER_ID, "models": 0, "fixes": [], "backup": "",
        "block_updated": False, "repair_only": bool(repair_only), "origin": origin,
    }
    if not path.is_file():
        result.update({"skipped": True, "reason": "opencode_not_detected"})
        return result
    try:
        original = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        result.update({"ok": False, "error": "opencode.jsonc nao esta em UTF-8"})
        return result
    except OSError as exc:
        result.update({"ok": False, "error": "nao foi possivel ler o arquivo (%s)" % type(exc).__name__})
        return result

    try:
        repaired, fixes = repair_jsonc(original)
    except JSONCError as exc:
        result.update({"ok": False, "error": str(exc), "line": exc.line, "column": exc.column})
        return result

    base_url = gateway_base_url()
    models: list[dict] = []
    new_text = repaired
    block_updated = False
    if not repair_only:
        models = selected_gateway_models()
        try:
            new_text, block_updated = _apply_managed_provider(repaired, models, base_url)
            sorted_text, provider_reordered = _sort_provider_keys(new_text)
            if provider_reordered:
                new_text = sorted_text
                block_updated = True
        except JSONCError as exc:
            result.update({"ok": False, "error": str(exc), "line": exc.line, "column": exc.column})
            return result

    result.update({"fixes": fixes, "models": len(models), "base_url": base_url,
                   "block_updated": block_updated})
    if new_text == original:
        return result

    backup = path.with_name(path.name + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    tmp = path.with_name(path.name + ".tmp")
    try:
        shutil.copyfile(path, backup)
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(new_text)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        result.update({"ok": False, "error": "falha ao gravar o arquivo (%s)" % type(exc).__name__})
        return result

    result.update({"ok": True, "changed": True, "backup": str(backup)})
    return result
