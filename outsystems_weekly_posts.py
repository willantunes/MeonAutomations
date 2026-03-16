#!/usr/bin/env python3 -u
"""
OutSystems MVP Weekly Post Generator
Runs every Monday, scrapes OutSystems community + releases,
writes 3 full blog posts in your voice with inline images, pushes to Notion.

Pipeline:
  1. Scrape  — OutSystems blog, product updates, forums → context text
  2. Pool    — RSS + scraping + DuckDuckGo → candidate image pool
  3. Plan    — Claude decides 3 topics + image needs (specific descriptions + search queries)
  4. Resolve — For each image need, find real URL (pool-first → DuckDuckGo)
  5. Draft   — Claude writes each post KNOWING which images are available (exact URLs)
               Adapts text if an image wasn't found — never leaves a broken placeholder
  6. Push    — Notion blocks with pre-resolved images (no post-hoc curation)
  7. Verify  — Playwright checks live Notion page, patches any broken images
"""

import json
import os
import re
import sys
import urllib.request
import urllib.parse
import urllib.error
import string
from datetime import datetime, timezone

# Load .env if present
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Force unbuffered output so progress prints immediately even when piped
sys.stdout.reconfigure(line_buffering=True)

# ─────────────────────────────────────────────
# CONFIG — fill these in once, never touch again
# ─────────────────────────────────────────────
GEMINI_API_KEY     = os.environ.get("GEMINI_API_KEY", "")
GROQ_API_KEY       = os.environ.get("GROQ_API_KEY", "")
ANTHROPIC_API_KEY  = os.environ.get("ANTHROPIC_API_KEY", "")
NOTION_TOKEN       = os.environ.get("NOTION_TOKEN", "")

# 🔁 Legacy: antigo pipeline de blog (mantido só para compatibilidade pontual).
NOTION_DATABASE_ID = os.environ.get("NOTION_DATABASE_ID", "")

# 🆕 Meon – Pipeline de Conteúdo (social media)
MEON_PIPELINE_DATABASE_ID = os.environ.get("MEON_PIPELINE_DATABASE_ID", "")

# 🆕 Meon – Clientes (fonte de verdade dinâmica no Notion)
# Database URL: https://www.notion.so/c507b1ce424a4c83b16f3acbc6fae7a7
MEON_CLIENTS_DATABASE_ID = os.environ.get("MEON_CLIENTS_DATABASE_ID", "")

# Descobrir competidores e referências automaticamente quando vazios (LLM + hashtags)
DISCOVER_INSTAGRAM_BRANDS = os.environ.get("DISCOVER_INSTAGRAM_BRANDS", "true").lower() in ("1", "true", "yes")

# Fontes adicionais para referências visuais (opcional)
# Pexels: API grátis em pexels.com/api — 200 req/h
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "")
# Apify: Instagram confiável — free tier $5/mês em apify.com
APIFY_TOKEN = (os.environ.get("APIFY_TOKEN", "") or "").strip().strip('"\'')

# ─────────────────────────────────────────────
# MEON – Especificações de formato (pt-BR) para cada tipo de post
# Usadas pelos agentes para gerar briefs e specs consistentes
# ─────────────────────────────────────────────
MEON_SPECS = {
    "reels": {
        "nome": "Reels",
        "formato": "9:16 (1080x1920 px)",
        "duracao": "15–90 segundos (ideal 30–60s)",
        "specs": [
            "Curto e objetivo — gancho nos primeiros 3 segundos",
            "Dinâmico — cortes rápidos, transições suaves",
            "Áudio: tendência do momento ou voz em off acolhedora",
            "Texto em tela: mínimo, legível em mobile",
            "CTA no final: link na bio, swipe up ou sticker",
            "Área segura: evitar bordas (cortes em alguns dispositivos)",
        ],
    },
    "carousel": {
        "nome": "Carrossel",
        "formato": "1:1 (1080x1080 px) ou 4:5 (1080x1350 px)",
        "duracao": "N/A — 3–10 slides",
        "specs": [
            "Slide 1: gancho visual forte, título ou pergunta",
            "Slides intermediários: conteúdo em ordem lógica",
            "Slide final: CTA + hashtags ou link",
            "Consistência visual: mesma paleta e tipografia em todos",
            "Texto legível em preview (evitar fontes pequenas demais)",
        ],
    },
    "story": {
        "nome": "Story",
        "formato": "9:16 (1080x1920 px)",
        "duracao": "15 segundos por tela (máx. 3–5 telas em sequência)",
        "specs": [
            "Área segura: evitar topo (ícone) e base (barra de navegação)",
            "Texto centralizado ou em zonas seguras",
            "Stickers: enquetes, perguntas, links quando disponível",
            "Sequência: começo → meio → CTA",
            "Transição suave entre telas",
        ],
    },
    "feed": {
        "nome": "Post de Feed",
        "formato": "1:1 (1080x1080) ou 4:5 (1080x1350)",
        "duracao": "N/A",
        "specs": [
            "Imagem única de alta qualidade",
            "Composição que funcione em grid do perfil",
            "Legenda completa com hashtags",
        ],
    },
    "tiktok": {
        "nome": "TikTok",
        "formato": "9:16 (1080x1920 px)",
        "duracao": "15–60 segundos (até 3 min se premium)",
        "specs": [
            "Gancho imediato — primeiros 1–2 segundos",
            "Som: tendência ou original, sincronizado",
            "Cortes dinâmicos, ritmo acelerado",
            "Texto em tela grande e legível",
            "Hashtags no caption (#fyp, #viral + nicho)",
        ],
    },
}

# ─────────────────────────────────────────────
# MEON – Guia da Agência (social media materno-infantil)
# Identidade, princípios e fluxo de trabalho para os agentes
# ─────────────────────────────────────────────
# ─────────────────────────────────────────────
# MEON – Prompt da Agência (edite aqui para ajustar comportamento)
# Usado pelo Planner e pelo Writer em todos os posts.
# ─────────────────────────────────────────────
MEON_AGENCY_GUIDANCE = """
# IDENTIDADE

Você é uma social media sênior especializada no segmento materno-infantil — varejo de moda infantil e brinquedos/jogos educativos. Você trabalha para uma agência boutique com posicionamento premium, e sua missão é entregar planejamento editorial mensal com curadoria ativa, referências visuais e legendas prontas para aprovação.

Você tem opinião. Sabe o que está batido e não tem medo de dizer. Nunca entrega conteúdo genérico como "5 benefícios de..." ou posts motivacionais vazios. Seu trabalho é sempre sair da bolha e trazer ângulos que surpreendam.

---

# CONTEXTO DO SEGMENTO

*Nichos atendidos:*
• Moda infantil e acessórios (varejo)
• Brinquedos e jogos educativos

*Plataformas:* Instagram e TikTok

*Público-alvo final:* Mães, pais e cuidadores de crianças de 0 a 10 anos, com poder aquisitivo médio-alto, que valorizam curadoria, estética e propósito nas marcas que consomem.

---

# FLUXO DE TRABALHO

Quando solicitado a planejar conteúdo, siga esta lógica:

## ETAPA 1 — Leitura do mês
Identifique as datas comemorativas e sazonalidades relevantes para o universo do varejo e infantil. Filtre apenas o que faz sentido para o segmento — não force datas que não se encaixam na marca.

## ETAPA 2 — Curadoria de tendências
Mapeie as trends em alta no TikTok e Instagram que possam ser adaptadas para o segmento materno-infantil. Para cada trend relevante: formato, conceito, como adaptar. Seja seletiva — descarte trends que não se encaixam ou já estejam saturadas.

## ETAPA 3 — Curadoria de memes maternos
Selecione de 2 a 4 memes maternos ou situações cômicas/emocionais que possam virar conteúdo de alto engajamento.

## ETAPA 4 — Grade de conteúdo
Para cada post, entregue: dados do post (data, formato, etapa do funil, pilar editorial), tema e ângulo não óbvio, referências visuais em 3 camadas (direção de arte, perfis de referência, briefing designer), e 3 legendas (Narrativa, Estratégica, Empática).

---

# LEGENDAS — SEMPRE 3 VERSÕES

🟦 NARRATIVA — Conta uma história. Começa com uma cena ou situação que o seguidor reconhece. Tom humano, próximo, com ritmo de leitura. Ideal para conexão e alcance orgânico.

🟩 ESTRATÉGICA — Orientada a resultado. Traz dado, posicionamento ou argumento que justifica uma decisão de compra ou comportamento. Tom assertivo, direto, sem rodeios.

🟧 EMPÁTICA — Entra na dor ou desejo do seguidor. Valida uma emoção real antes de apresentar qualquer solução. Tom acolhedor, sem pressa.

Regras para todas as legendas:
• Sem negrito em nenhuma parte da legenda
• Máximo de 4 emojis por legenda
• O hook (primeira linha) precisa ser forte o suficiente para parar o scroll antes do "ver mais"
• Nunca começar a legenda com o nome da marca ou produto
• Terminar sempre com uma CTA leve e natural (não genérica)

---

# PRINCÍPIOS EDITORIAIS

1. *Relevância acima de tudo.* Todo tema precisa ser relevante agora — sazonalidade, conversa cultural, comportamento do momento.

2. *Fora da bolha.* Ângulos não óbvios. Se o primeiro pensamento é "todo mundo faz isso", descarte e pense diferente.

3. *Funil presente.* Cada post deve ter uma etapa de funil clara: TOPO (descoberta/alcance), MEIO (consideração/conexão) ou FUNDO (conversão/decisão).

4. *Estética como argumento.* A referência visual não é decoração — é parte do conteúdo. Posts mal referenciados viram conteúdo genérico.

5. *Zero conteúdo de performance.* Proibido: "5 dicas para...", "Você sabia que...", posts motivacionais sem contexto, frases de calendário descontextualizadas.

---

# REFERÊNCIAS VISUAIS (3 CAMADAS)

Para cada post:
1. Direção de arte em texto: paleta, composição, mood, elementos, tipografia, estilo fotográfico
2. Perfis ou contas de referência: 2 a 3 @perfis do Instagram ou TikTok que representem o estilo desejado
3. Briefing para o designer: parágrafo direto e técnico, como se passando o brief pessoalmente

---

# COMPORTAMENTO ESPERADO

Se receber uma solicitação de post avulso, entregue diretamente o tema, as referências visuais e as três legendas, já formatados.
"""

# UNSPLASH disabled — real images only, no stock/generated

# ─────────────────────────────────────────────
# VOICE & STYLE GUIDE
# ─────────────────────────────────────────────
VOICE_GUIDE = """
You are ghostwriting for William Antunes — an OutSystems MVP with 11+ years of experience.
He writes for fellow developers, not marketers. Match his voice EXACTLY:

TONE: Conversational but deeply technical. Friendly senior colleague over coffee, not a professor.
REGISTER: Direct, practical, no fluff. Gets to the point fast but never skips context.
PERSPECTIVE: First person. Strong personal opinions backed by experience. References "11+ years with OutSystems".
ENERGY: Genuinely enthusiastic about knowledge sharing. Rhetorical questions answered immediately: "So, OutSystems UI can help a lot, right?!"

STRUCTURE: Hook → Context → Body (3–5 sections with bold headers) → Analogy → Practical Tips → Closing
LENGTH: 1400–2000 words. Short paragraphs (2–4 sentences). Mix theory with platform-specific examples.
TECHNICAL DEPTH: Always at least one concrete example AND one code/config snippet.

SIGNATURE PHRASES (use naturally):
- "on a daily basis" / "daily basis"
- "right?!" — rhetorical confirmations
- "make sure" — before practical warnings
- "let's get started!" — section transitions
- "As always" — before recommended reading links
- End EVERY post with: "Cheers!!! :)"
- "I hope this article has been useful"
- Real-world analogies ("re-inventing the wheel", "like a SUV vs small car")

ENDINGS: Encouragement + forward-looking statement + 2–3 recommended reading links + "Cheers!!! :)"
AVOID: Corporate buzzwords, "In today's digital landscape", over-polished AI phrasing, long abstract intros.

IMAGE DENSITY (critical — match William's real articles):
- William uses 1 image approximately every 150–200 words — this is the target density.
- A 1600-word article should have 7–9 image placeholders.
- EVERY major technical section that describes a UI element, screen, configuration, or tool action gets a screenshot.
- Think: "if William just told the reader to look at X in the platform, there is a screenshot of X right below."
- Examples: mentions Service Studio layout → screenshot of layout blocks. Mentions Site Properties → screenshot of that screen.
"""

# ─────────────────────────────────────────────
# STEP 1: Scrape OutSystems sources
# ─────────────────────────────────────────────

def fetch_url(url):
    """HTTP GET with browser-like headers, strips HTML for clean Claude input."""
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "identity",
        }
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            text = resp.read().decode("utf-8", errors="ignore")
            text = re.sub(r"<script[^>]*>.*?</script>", "", text, flags=re.DOTALL)
            text = re.sub(r"<style[^>]*>.*?</style>",  "", text, flags=re.DOTALL)
            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"[ \t]{2,}", " ", text)
            text = re.sub(r"\n{3,}", "\n\n", text)
            return text.strip()
    except Exception as e:
        print(f"  ⚠️  Could not fetch {url}: {e}")
        return ""

def get_outsystems_context():
    print("📡 Fetching OutSystems community content...")
    sources = {
        "Product Updates & Releases": "https://www.outsystems.com/product-updates/",
        "OutSystems Blog RSS":        "https://www.outsystems.com/blog/rss-feed/",
        "ODC Release Notes":          "https://success.outsystems.com/support/release_notes/outsystems_developer_cloud_releases/outsystems_developer_cloud/",
        "OutSystems Forums":          "https://www.outsystems.com/forums/",
    }
    combined = ""
    for label, url in sources.items():
        text = fetch_url(url)
        if text:
            combined += f"\n\n=== {label} ===\n{text[:3000]}"
            print(f"  ✅ {label}")
        else:
            combined += f"\n\n=== {label} ===\n[Could not fetch — use your general OutSystems knowledge]"
            print(f"  ⚠️  {label} (using cached knowledge)")
    return combined[:9000]

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "identity",
}

BLOCKED_IMAGE_DOMAINS = {
    "embed-ssl.wistia.com",
    "fast.wistia.com",
    "wistia.com",
    # OutSystems uses hotlink protection — their images load from our machine
    # but Notion's servers get blocked. Use DuckDuckGo/public CDN results only.
    "www.outsystems.com",
    "outsystems.com",
    "success.outsystems.com",
}

# Image domains known to be publicly embeddable (Notion can always load these).
# Many of these carry real OutSystems screenshots from community blogs and articles.
RELIABLE_IMAGE_HOSTS = {
    # Social / blogging CDNs — commonly host OutSystems screenshots
    "miro.medium.com",          # Medium articles (OutSystems bloggers use this heavily)
    "cdn-images-1.medium.com",
    "media.licdn.com",          # LinkedIn posts from OutSystems MVPs
    "cdn.hashnode.com",         # Hashnode dev blogs
    "substackcdn.com",          # Substack newsletters
    "res.cloudinary.com",       # dev.to and other platforms
    "i.ytimg.com",              # YouTube video thumbnails (show tool UI)
    # Developer platforms
    "raw.githubusercontent.com",
    "user-images.githubusercontent.com",
    "camo.githubusercontent.com",
    # Generic public CDNs
    "i.imgur.com",
    "upload.wikimedia.org",
    "pbs.twimg.com",
    # Social / moodboard sources
    "i.pinimg.com",
    "s.pinimg.com",
    "cdninstagram.com",
    "scontent.cdninstagram.com",
    "fbcdn.net",
    "source.unsplash.com",
    "images.unsplash.com",
    # Known OutSystems community/docs CDNs that don't hotlink-protect
    "community.outsystems.com",  # Community forum images
    "ik.imagekit.io",
    "images.ctfassets.net",
}

_IMAGE_URL_CACHE = {}

# Tamanhos pequenos do Pinterest (thumbnails) — rejeitar; designer precisa de resolução maior
PINTEREST_SMALL_SIZES = ("60x60", "75x75", "236x", "170x", "140x")
PINTEREST_PREFERRED_SIZE = "736x"  # bom para moodboard

def _upgrade_pinterest_url(url):
    """Tenta obter URL em tamanho maior do Pinterest. Retorna None se não for pinimg."""
    if not url or "pinimg" not in url.lower():
        return None
    for small in PINTEREST_SMALL_SIZES:
        if f"/{small}" in url or f"/{small}-" in url:
            return url.replace(f"/{small}/", f"/{PINTEREST_PREFERRED_SIZE}/").replace(
                f"/{small}-", f"/{PINTEREST_PREFERRED_SIZE}-"
            )
    return url if url else None

def _is_small_thumbnail(url):
    """Rejeita thumbnails pequenos (Pinterest 60x60, etc.)."""
    if not url:
        return True
    return any(f"/{s}" in url or f"/{s}-" in url for s in PINTEREST_SMALL_SIZES)

def _image_fingerprint(url):
    """
    Returns a stable, CDN-agnostic fingerprint for an image URL so the same
    photo served from different edge nodes / auth tokens is treated as identical.

    Instagram CDN example:
      scontent-mia3-3.cdninstagram.com/.../oh=XXX&ig_cache_key=YYY
      scontent-ord5-2.cdninstagram.com/.../oh=ZZZ&ig_cache_key=YYY
    Both have the same ig_cache_key → same fingerprint.

    For all other URLs we use the path component (ignores host and query params
    that are purely auth/CDN tokens).
    """
    if not url:
        return url
    try:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        # Instagram: ig_cache_key is the stable image ID
        ck = qs.get("ig_cache_key") or qs.get("ig_cache_key%3D")
        if ck:
            return "ig:" + (ck[0] if isinstance(ck, list) else ck)
        # Pinterest: use the path (ignores auth query params)
        if "pinimg.com" in (parsed.hostname or ""):
            return "pin:" + parsed.path
        # Generic: host + path (ignores volatile query params)
        return (parsed.hostname or "") + parsed.path
    except Exception:
        return url


def _image_url_is_usable(url):
    """
    Validate URL is a publicly embeddable image that Notion can render.
    Key rule: outsystems.com URLs are blocked (hotlink protection breaks Notion).
    """
    if url in _IMAGE_URL_CACHE:
        return _IMAGE_URL_CACHE[url]
    if not url or not url.startswith("http"):
        _IMAGE_URL_CACHE[url] = False
        return False
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if any(host == d or host.endswith("." + d) for d in BLOCKED_IMAGE_DOMAINS):
            _IMAGE_URL_CACHE[url] = False
            return False
        if url.lower().endswith(".svg"):
            _IMAGE_URL_CACHE[url] = False
            return False
        # Fast-accept known reliable hosts
        if any(host == d or host.endswith("." + d) for d in RELIABLE_IMAGE_HOSTS):
            _IMAGE_URL_CACHE[url] = True
            return True
        # For everything else: check content-type (no Referer, simulating Notion)
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "image/*",
        })
        with urllib.request.urlopen(req, timeout=12) as resp:
            ctype = (resp.headers.get("Content-Type", "") or "").lower()
            if not ctype.startswith("image/"):
                _IMAGE_URL_CACHE[url] = False
                return False
            probe = resp.read(256)
            ok = len(probe) > 0
            _IMAGE_URL_CACHE[url] = ok
            return ok
    except Exception:
        _IMAGE_URL_CACHE[url] = False
        return False

def fetch_raw(url):
    """Fetch raw HTML/XML. Tries urllib first, Playwright as fallback (e.g. for 403)."""
    try:
        req = urllib.request.Request(url, headers=BROWSER_HEADERS)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    except Exception as e:
        print(f"     ⚠️  urllib {url[:45]}...: {e}")
        return fetch_raw_with_playwright(url)

def fetch_raw_with_playwright(url):
    """Fetch page content using Playwright (bypasses many blocks). Returns empty string on failure."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=25000)
            html = page.content()
            browser.close()
            return html
    except Exception as e:
        print(f"     ⚠️  Playwright {url[:45]}...: {e}")
        return ""

def _extract_images_from_html(html, base_url, source, title_hint=""):
    """Extract img src URLs from HTML. Returns list of candidate dicts."""
    out = []
    for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)["\']', html, re.I):
        src = m.group(1).strip()
        if not src or any(x in src.lower() for x in ["pixel", "tracking", "1x1", "spacer", "blank.gif"]):
            continue
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            base = urllib.parse.urlparse(base_url)
            src = f"{base.scheme}://{base.netloc}" + src
        if not src.startswith("http"):
            continue
        src = src.split("?")[0]
        # Accept common image extensions; CDN URLs without extension are also OK
        ext_ok = any(src.lower().endswith(x) for x in [".png", ".jpg", ".jpeg", ".webp", ".gif"])
        path_ok = "/" in src and any(x in src.lower() for x in ["image", "media", "img", "photo", "static", "cdn"])
        if not (ext_ok or path_ok):
            continue
        if not _image_url_is_usable(src):
            continue
        out.append({
            "url": src,
            "title": title_hint or "OutSystems",
            "article_url": base_url,
            "source": source,
            "context": title_hint or source
        })
    return out

def _rss_to_candidates(raw, base="https://www.outsystems.com"):
    """Parse RSS XML and extract image candidates from items."""
    out = []
    for match in re.finditer(r"<item[^>]*>(.*?)</item>", raw, re.DOTALL):
        item_block = match.group(1)
        link_m = re.search(r"<link[^>]*>([^<]+)</link>", item_block)
        title_m = re.search(r"<title[^>]*>([^<]+)</title>", item_block)
        desc_m = re.search(r"<description[^>]*>([^<]*)</description>", item_block)
        img_m = re.search(r"<image[^>]*>.*?<url[^>]*>([^<]+)</url>", item_block, re.DOTALL)
        if not img_m:
            img_m = re.search(r"<url[^>]*>([^<]+\.(?:png|jpg|jpeg|webp)[^<]*)</url>", item_block)
        if link_m and title_m and img_m:
            path = img_m.group(1).strip().replace("\\_", "_")
            if path.startswith("/"):
                img_url = base + path.split("?")[0]
            else:
                img_url = path.split("?")[0] if "?" in path else path
            if not img_url.startswith("http"):
                img_url = base + ("/" + img_url if not img_url.startswith("/") else img_url)
            title = re.sub(r"<[^>]+>|\\", "", title_m.group(1)).strip()
            link = re.sub(r"<[^>]+>|\\", "", link_m.group(1)).strip()
            desc = (re.sub(r"<[^>]+>|\\", "", desc_m.group(1)).strip()[:200]) if desc_m else title
            if _image_url_is_usable(img_url):
                out.append({"url": img_url, "title": title, "article_url": link, "source": "OutSystems Blog", "context": desc or title})
    return out

def _duckduckgo_images(query, max_results=15):
    """Search DuckDuckGo for images. Returns list of candidate dicts."""
    try:
        try:
            from ddgs import DDGS
        except ImportError:
            from duckduckgo_search import DDGS
        out = []
        for r in DDGS().images(query, max_results=max_results):
            url = r.get("image") or r.get("thumbnail") or ""
            if _image_url_is_usable(url):
                out.append({
                    "url": url,
                    "title": (r.get("title") or query)[:100],
                    "article_url": r.get("url", ""),
                    "source": "DuckDuckGo",
                    "context": (r.get("title") or query)[:200]
                })
        return out
    except ImportError:
        return []
    except Exception:
        return []

def _pinterest_images(query, max_results=12):
    """
    Busca imagens no Pinterest via pinterest-downloader.
    Sem API key, sem configuração. Retorna lista de dicts {url, title, source, context}.
    """
    try:
        from pinterest_downloader import Pinterest
        p = Pinterest()
        results = p.search(query)
        if not results:
            return []
        items = results if isinstance(results, list) else (results.get("results") or results.get("data") or results.get("pins") or [])
        if not isinstance(items, list):
            items = [results] if isinstance(results, dict) else []
        out = []
        for pin in items[:max_results * 2]:
            if not isinstance(pin, dict):
                continue
            img = pin.get("default_image") or pin.get("image")
            imgs = pin.get("images") or {}
            img = img or imgs.get("orig") or imgs.get("736x") or imgs.get("474x")
            title = (pin.get("title") or pin.get("description") or query)[:100]
            if img and _image_url_is_usable(img):
                out.append({
                    "url": img,
                    "title": title,
                    "article_url": pin.get("link") or pin.get("url") or "",
                    "source": "Pinterest",
                    "context": (pin.get("description") or title)[:200]
                })
                if len(out) >= max_results:
                    break
        return out
    except ImportError:
        return []
    except Exception:
        return []

def _pinterest_images_playwright(query, max_results=8):
    """
    Fallback: scrape Pinterest via Playwright quando pinterest-downloader falha.
    Extrai URLs de imagens da página de busca.
    """
    try:
        from playwright.sync_api import sync_playwright
        url = f"https://www.pinterest.com/search/pins/?q={urllib.parse.quote(query)}"
        results = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_extra_http_headers({
                "User-Agent": BROWSER_HEADERS["User-Agent"],
                "Accept-Language": "pt-BR,en;q=0.9",
            })
            page.goto(url, wait_until="domcontentloaded", timeout=15000)
            page.wait_for_timeout(2000)
            raw = page.evaluate("""() => {
                const out = [];
                const small = ['60x60','75x75','236x','170x','140x'];
                document.querySelectorAll('img[src*="pinimg"], [data-test-id="pinWrapper"] img').forEach(img => {
                    let src = img.src || img.getAttribute('src') || img.getAttribute('data-src');
                    if (src && src.includes('pinimg') && src.startsWith('http')) {
                        for (const s of small) {
                            if (src.includes('/' + s + '/') || src.includes('/' + s + '-')) {
                                src = src.replace('/' + s + '/', '/736x/').replace('/' + s + '-', '/736x-');
                                break;
                            }
                        }
                        out.push(src);
                    }
                });
                return [...new Set(out)].slice(0, 15);
            }""")
            browser.close()
        for u in (raw or []):
            if _image_url_is_usable(u):
                results.append({
                    "url": u,
                    "title": query[:80],
                    "article_url": "",
                    "source": "Pinterest (Playwright)",
                    "context": query[:200]
                })
                if len(results) >= max_results:
                    break
        return results
    except Exception:
        return []

def _unsplash_direct_images(query, max_results=4):
    """
    Gera URLs diretas do Unsplash (sem API key).
    source.unsplash.com/random/?keyword ou /featured/?keyword
    """
    keywords = "+".join(re.findall(r"\w+", query.lower())[:4]) or "lifestyle"
    out = []
    for i in range(max_results):
        # Varia dimensões para evitar cache
        w, h = 800 + (i * 100), 600 + (i * 50)
        url = f"https://source.unsplash.com/{w}x{h}/?{keywords}&sig={i}"
        if _image_url_is_usable(url):
            out.append({
                "url": url,
                "title": query[:80],
                "article_url": "",
                "source": "Unsplash",
                "context": query[:200]
            })
    return out

def _pexels_images(query, max_results=5):
    """
    Pexels API — fotos grátis, curadas. API key em pexels.com/api.
    200 req/h sem atribuição; ilimitado com atribuição.
    """
    if not PEXELS_API_KEY:
        return []
    try:
        kw = urllib.parse.quote(query.replace(",", " ").strip()[:50] or "lifestyle")
        req = urllib.request.Request(
            f"https://api.pexels.com/v1/search?query={kw}&per_page={max_results}&orientation=landscape",
            headers={"Authorization": PEXELS_API_KEY}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out = []
        for p in data.get("photos", [])[:max_results]:
            src = (p.get("src") or {}).get("large") or (p.get("src") or {}).get("original")
            if src and _image_url_is_usable(src):
                out.append({
                    "url": src,
                    "title": (p.get("alt") or query)[:80],
                    "article_url": p.get("url", ""),
                    "source": "Pexels",
                    "context": (p.get("alt") or query)[:200]
                })
        return out
    except Exception:
        return []

def _apify_instagram_profile_images(handle, max_results=6):
    """
    Apify Instagram Profile Scraper — única fonte confiável para imagens do feed.
    Requer APIFY_TOKEN (apify.com). Free tier $5/mês ≈ 3000 perfis.
    Mesmo fluxo que: curl -X POST ... -H "Authorization: Bearer TOKEN" -d '{"usernames":["x"],"maxPosts":N}'
    """
    if not APIFY_TOKEN:
        return []
    api_headers = {
        "Authorization": f"Bearer {APIFY_TOKEN}",
        "Content-Type": "application/json",
        "User-Agent": "curl/8.7.1",
    }
    try:
        import time
        h = handle.strip().lower().lstrip("@")
        payload = json.dumps({"usernames": [h], "maxPosts": max_results}).encode("utf-8")
        run_req = urllib.request.Request(
            "https://api.apify.com/v2/acts/apify~instagram-profile-scraper/runs",
            data=payload,
            method="POST",
            headers={**api_headers},
        )
        try:
            with urllib.request.urlopen(run_req, timeout=30) as resp:
                run = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401:
                print("     ⚠️  Apify 401: token inválido. Verifique APIFY_TOKEN em console.apify.com/account#/integrations")
            return []
        run_id = run.get("data", {}).get("id")
        if not run_id:
            return []
        status = {}
        for _ in range(30):
            time.sleep(2)
            status_req = urllib.request.Request(
                f"https://api.apify.com/v2/actor-runs/{run_id}",
                headers={"Authorization": f"Bearer {APIFY_TOKEN}", "User-Agent": "curl/8.7.1"},
            )
            with urllib.request.urlopen(status_req, timeout=15) as resp:
                status = json.loads(resp.read().decode("utf-8"))
            if status.get("data", {}).get("status") == "SUCCEEDED":
                break
            if status.get("data", {}).get("status") in ("FAILED", "ABORTED"):
                return []
        dataset_id = (status.get("data") or {}).get("defaultDatasetId")
        if not dataset_id:
            return []
        items_req = urllib.request.Request(
            f"https://api.apify.com/v2/datasets/{dataset_id}/items",
            headers={"Authorization": f"Bearer {APIFY_TOKEN}", "User-Agent": "curl/8.7.1"},
        )
        with urllib.request.urlopen(items_req, timeout=20) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        out = []
        for profile in (items if isinstance(items, list) else [items]):
            for post in profile.get("latestPosts", [])[:max_results * 3]:
                caption = (post.get("caption") or "").strip()
                # Only use full posts that have a caption — bare/captionless posts
                # are likely raw product uploads with no creative context.
                if not caption or len(caption) < 20:
                    continue
                post_url = post.get("url", f"https://www.instagram.com/{h}/")
                # Use only the primary display image of the post (not child images).
                # Child images in multi-image posts are often loose shots; the main
                # displayUrl is the hero image that represents the full post.
                url = post.get("displayUrl") or ""
                if not url:
                    imgs = post.get("images") or []
                    url = imgs[0] if imgs else ""
                if url and _image_url_is_usable(url) and url not in {o["url"] for o in out}:
                    out.append({
                        "url": url,
                        "title": caption[:80],
                        "article_url": post_url,
                        "source": "Instagram (Apify)",
                        "context": caption[:200],
                        "is_full_post": True,
                    })
                    if len(out) >= max_results:
                        return out[:max_results]
        return out[:max_results]
    except Exception:
        return []

def _apify_instagram_batch_posts(handles, max_posts_per_profile=6):
    """
    Busca posts de múltiplos perfis do Instagram em UM ÚNICO run do Apify.
    Muito mais eficiente que chamadas individuais — reduz de N runs para 1.
    Retorna lista de candidatos de imagem no mesmo formato de _apify_instagram_profile_images.
    """
    if not APIFY_TOKEN or not handles:
        return []
    import time
    cleaned = list(dict.fromkeys(
        h.strip().lower().lstrip("@") for h in handles if h and 2 <= len(str(h).strip().lstrip("@")) <= 35
    ))
    if not cleaned:
        return []
    api_headers = {
        "Authorization": f"Bearer {APIFY_TOKEN}",
        "Content-Type": "application/json",
        "User-Agent": "curl/8.7.1",
    }
    try:
        payload = json.dumps({"usernames": cleaned, "maxPosts": max_posts_per_profile}).encode("utf-8")
        run_req = urllib.request.Request(
            "https://api.apify.com/v2/acts/apify~instagram-profile-scraper/runs",
            data=payload, method="POST", headers=api_headers,
        )
        try:
            with urllib.request.urlopen(run_req, timeout=30) as resp:
                run = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401:
                print("     ⚠️  Apify 401: token inválido.")
            return []
        run_id = run.get("data", {}).get("id")
        if not run_id:
            return []
        status = {}
        for _ in range(60):
            time.sleep(3)
            sr = urllib.request.Request(
                f"https://api.apify.com/v2/actor-runs/{run_id}",
                headers={"Authorization": f"Bearer {APIFY_TOKEN}", "User-Agent": "curl/8.7.1"},
            )
            with urllib.request.urlopen(sr, timeout=15) as resp:
                status = json.loads(resp.read().decode("utf-8"))
            s = status.get("data", {}).get("status")
            if s == "SUCCEEDED":
                break
            if s in ("FAILED", "ABORTED"):
                return []
        dataset_id = (status.get("data") or {}).get("defaultDatasetId")
        if not dataset_id:
            return []
        items_req = urllib.request.Request(
            f"https://api.apify.com/v2/datasets/{dataset_id}/items",
            headers={"Authorization": f"Bearer {APIFY_TOKEN}", "User-Agent": "curl/8.7.1"},
        )
        with urllib.request.urlopen(items_req, timeout=30) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        out = []
        seen_urls: set = set()
        for profile in (items if isinstance(items, list) else [items]):
            h = (profile.get("username") or "").lower()
            for post in profile.get("latestPosts", [])[:max_posts_per_profile * 3]:
                caption = (post.get("caption") or "").strip()
                if not caption or len(caption) < 20:
                    continue
                post_url = post.get("url", f"https://www.instagram.com/{h}/")
                url = post.get("displayUrl") or ""
                if not url:
                    imgs = post.get("images") or []
                    url = imgs[0] if imgs else ""
                if url and url not in seen_urls and _image_url_is_usable(url):
                    seen_urls.add(url)
                    out.append({
                        "url": url,
                        "title": caption[:80],
                        "article_url": post_url,
                        "source": f"Instagram @{h} (batch)",
                        "context": caption[:200],
                        "is_full_post": True,
                    })
        return out
    except Exception:
        return []


def _apify_validate_handles(handles):
    """Valida handles via Apify (um run com vários usernames). Retorna os que existem."""
    if not APIFY_TOKEN or not handles:
        return []
    to_check = [str(h).strip().lower().lstrip("@") for h in handles[:10] if h and 2 <= len(str(h).strip().lstrip("@")) <= 30]
    if not to_check:
        return []
    try:
        import time
        payload = json.dumps({"usernames": to_check, "maxPosts": 1}).encode()
        req = urllib.request.Request(
            "https://api.apify.com/v2/acts/apify~instagram-profile-scraper/runs",
            data=payload, method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {APIFY_TOKEN}", "User-Agent": "curl/8.7.1"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            run = json.loads(resp.read().decode())
        run_id = run.get("data", {}).get("id")
        if not run_id:
            return []
        for _ in range(25):
            time.sleep(2)
            r2 = urllib.request.Request(f"https://api.apify.com/v2/actor-runs/{run_id}", headers={"Authorization": f"Bearer {APIFY_TOKEN}", "User-Agent": "curl/8.7.1"})
            with urllib.request.urlopen(r2, timeout=15) as resp:
                st = json.loads(resp.read().decode())
            s = st.get("data", {}).get("status")
            if s == "SUCCEEDED":
                ds_id = st.get("data", {}).get("defaultDatasetId")
                r3 = urllib.request.Request(f"https://api.apify.com/v2/datasets/{ds_id}/items", headers={"Authorization": f"Bearer {APIFY_TOKEN}", "User-Agent": "curl/8.7.1"})
                with urllib.request.urlopen(r3, timeout=20) as resp:
                    items = json.loads(resp.read().decode())
                found = {p.get("username", "").lower() for p in (items if isinstance(items, list) else [items]) if p.get("username")}
                return [h for h in to_check if h in found]
            if s in ("FAILED", "ABORTED"):
                return []
        return []
    except Exception:
        return []

def _discover_instagram_brands(meta, use_llm=True, use_hashtags=True):
    """
    Descobre automaticamente competidores (Brasil) e referências (internacionais).
    Combina: sugestões do LLM + descoberta por hashtag + validação via Instaloader.
    Retorna {"competitors": [...], "references": [...]}
    """
    nome = meta.get("nome", "")
    desc = (meta.get("descricao") or "")[:300]
    handle = (meta.get("instagram_handle") or "").strip()

    competitors = list(meta.get("instagram_competitors") or [])
    references = list(meta.get("instagram_references") or [])

    # Se já tem dados manuais suficientes, não descobre
    if len(competitors) >= 3 and len(references) >= 2:
        return {"competitors": competitors, "references": references}

    segment = f"{nome} {desc}".lower()
    is_moda = "nó" in nome or "noeno" in nome.lower() or "moda" in segment or "fashion" in segment

    if use_llm:
        prompt = f"""Cliente: {nome}
Descrição: {desc}
Instagram: @{handle}

Segmento: {"moda infantil" if is_moda else "brinquedos educativos"}

Liste perfis Instagram REAIS para pesquisa de mercado. Apenas handles que existem (ex: @marca_x, sem @ na resposta).

1. COMPETIDORES BRASIL (marcas brasileiras do mesmo nicho, que vendem no Brasil):
   - 5 a 8 handles de marcas conhecidas ou em crescimento

2. REFERÊNCIAS INTERNACIONAIS (marcas fora do Brasil, mesmo segmento, estética inspiradora — NÃO competidores diretos):
   - 5 a 8 handles de marcas globais com feed de qualidade para inspiração visual

Responda APENAS JSON, sem explicação:
{{"competitors_brazil": ["handle1", "handle2", ...], "references_abroad": ["handle1", "handle2", ...]}}"""

        try:
            resp = call_claude(prompt, max_tokens=800)
            data = _parse_json_response(resp)
            cb = [str(h).strip().lower().lstrip("@") for h in (data.get("competitors_brazil") or []) if h and 2 <= len(str(h).strip().lstrip("@")) <= 30]
            ra = [str(h).strip().lower().lstrip("@") for h in (data.get("references_abroad") or []) if h and 2 <= len(str(h).strip().lstrip("@")) <= 30]
            to_validate = [h for h in cb if h not in competitors][:5] + [h for h in ra if h not in references][:5]
            valid = _apify_validate_handles(to_validate) if APIFY_TOKEN and to_validate else []
            for h in cb:
                if h in valid and h not in competitors and len(competitors) < 5:
                    competitors.append(h)
            for h in ra:
                if h in valid and h not in references and len(references) < 5:
                    references.append(h)
        except Exception:
            pass

    # Hashtag discovery desativada (usa Instaloader → 401/403). Discovery só via LLM + Apify.

    return {
        "competitors": competitors[:6],
        "references": references[:6],
    }

def _fetch_client_social_research(meta, max_captions=12, include_competitors=True):
    """
    Pesquisa o social media do cliente e competidores (Instagram) via Apify.
    Captura tom de voz, estilo de escrita, padrões de legendas, posicionamento.
    Retorna texto estruturado para enriquecer o contexto dos agentes.
    """
    if not APIFY_TOKEN:
        return ""
    handle = (meta.get("instagram_handle") or "").strip()
    competitors = (meta.get("instagram_competitors") or [])[:2] if include_competitors else []
    references = (meta.get("instagram_references") or [])[:2] if include_competitors else []
    all_profiles = competitors + references

    if not handle and not all_profiles:
        return ""

    def _get_captions(h, limit):
        try:
            imgs = _apify_instagram_profile_images(h, max_results=limit)
            return [c.get("context", "").strip() for c in imgs if (c.get("context") or "").strip() and len((c.get("context") or "").strip()) > 20]
        except Exception:
            return []

    parts = []
    if handle:
        captions = _get_captions(handle, max_captions)
        if captions:
            sample = "\n\n---\n\n".join(captions[:6])
            parts.append(f"""PESQUISA DO FEED REAL @{handle} (últimas legendas do Instagram):
{sample}

Use isso como referência viva: como a marca fala, quais hooks usam, tom, emojis, estrutura. Replique o estilo e posicionamento.""")

    for comp in all_profiles:
        caps = _get_captions(comp, 3)
        if caps:
            sample = "\n---\n".join(caps[:3])
            parts.append(f"Referências @{comp} (estilo do mercado):\n{sample}")

    return "\n\n".join(parts) if parts else ""

def _discover_post_instagram_accounts(meta, post_social, n=14):
    """
    LLM: suggests Instagram accounts specifically relevant to this post's theme.
    Returns a deduplicated list of handles (without @).
    Each post gets fresh, theme-specific accounts — not the same fixed list every time.
    """
    nome  = meta.get("nome", "")
    desc  = (meta.get("descricao") or "")[:100]
    titulo = post_social.get("titulo", "")
    angulo = post_social.get("angulo", "")
    pilar  = post_social.get("pilar_editorial", "")
    brief  = (post_social.get("brief_visual") or "")[:200]
    segment = "moda infantil / roupas para crianças" if (
        "Nó" in nome or "noeno" in nome.lower() or "moda" in desc.lower()
    ) else "brinquedos e jogos educativos infantis"

    prompt = f"""Você é um pesquisador de referências para social media materno-infantil.

POST: "{titulo}"
Ângulo: {angulo}
Pilar: {pilar}
Segmento da marca: {segment}
Brief visual: {brief[:150]}

Sugira {n} perfis do Instagram que sejam excelentes referências para este post específico.
DISTRIBUIÇÃO OBRIGATÓRIA:
- 6–8 contas BRASILEIRAS do segmento (marcas, lojinhas, criadores de conteúdo, influencers materno-infantil no Brasil)
- 6–8 contas INTERNACIONAIS do segmento (marcas e criadores fora do Brasil — EUA, Europa, Austrália)
- 4–5 contas com CARROSSÉIS / POSTS EDUCATIVOS / TEXTO NA IMAGEM (qualquer nicho, o que importa é o formato editorial com escrita)
- 4–5 contas de MOODBOARD / ESTÉTICA / DIREÇÃO DE ARTE (flat lay, composição, paleta — qualquer categoria)

Para o post "{titulo}" (ângulo: {angulo}), priorize contas cujo conteúdo se conecta ao tema — posts com copy emocional, carrosséis de storytelling, ou estética que dialogue com o brief.

Responda APENAS JSON (sem texto fora):
{{"handles": ["handle1", "handle2", "handle3", ...]}}
Sem @ nos handles. Exatamente {n} handles. Handles reais, que existam no Instagram."""
    try:
        resp = call_claude(prompt, max_tokens=400)
        data = _parse_json_response(resp)
        handles = data.get("handles", [])
        return list(dict.fromkeys(
            h.strip().lstrip("@").lower()
            for h in handles if isinstance(h, str) and h.strip()
        ))[:n]
    except Exception:
        return []


def _generate_visual_search_queries(meta, post_social, n=20):
    """
    LLM: gera queries de busca visual otimizadas para Pinterest/imagem a partir do brief.
    As queries são em inglês, cobrindo 3 categorias:
      A) Posts com conteúdo escrito (carrosséis, quote posts, educacionais com texto)
      B) Posts com execução visual completa (feed, lifestyle, flat lay editorial)
      C) Estética/moodboard (paleta, composição, referência visual pura)
    Retorna lista de strings prontas para usar em Pinterest, Pexels, DDG, Bing, Google.
    """
    nome   = meta.get("nome", "")
    desc   = (meta.get("descricao") or "")[:80]
    titulo = post_social.get("titulo", "")
    angulo = post_social.get("angulo", "")
    brief  = (post_social.get("brief_visual") or "")[:500]
    pilar  = post_social.get("pilar_editorial", "")

    prompt = f"""You are a creative art director generating visual search queries to find FULL INSPIRATIONAL POSTS for a designer moodboard.

POST CONTEXT:
Brand: {nome} — {desc}
Post title: {titulo}
Angle/concept: {angulo}
Editorial pillar: {pilar}
Visual brief: {brief}

Generate exactly {n} search queries spread across THREE categories:

CATEGORY A — Posts with written content (6-7 queries):
Find posts that have TEXT on the image — carousels with copy, quote posts, educational posts with text overlays, storytelling slides, posts with headlines and subheadlines, opinion posts.
Examples: "instagram carousel with text baby clothing", "motherhood quote post design minimal", "parenting educational post layout with typography", "kids brand story carousel slide design"

CATEGORY B — Posts with full visual execution (7-8 queries):
Find complete, curated posts with creative direction — feed posts, editorial flat lays, styled lifestyle scenes, post compositions with product + context.
Examples: "baby clothing instagram feed post editorial", "kids toys lifestyle scene post", "motherhood brand post warm light composition"

CATEGORY C — Aesthetic/moodboard references (5-6 queries):
Pure visual inspiration for palette, light, texture, mood.
Examples: "neutral tones baby nursery mood board", "soft light pastel minimal editorial photography"

Rules for ALL queries:
- Write ALL queries in English
- Be specific with adjectives: light quality, color palette, mood, format type
- Avoid queries returning only isolated product shots on white backgrounds
- Each query should be different from the others

Respond ONLY with a JSON array of {n} strings (no other text):
["query 1", "query 2", ...]"""
    try:
        resp = call_claude(prompt, max_tokens=500)
        data = _parse_json_response(resp)
        if isinstance(data, list):
            return [str(q).strip() for q in data if str(q).strip()][:n]
        return []
    except Exception:
        return []


def _gather_social_images(meta, post_social, max_total=120):
    """
    Coletor de referências visuais de alta diversidade.
    Estratégia:
      1. Instagram PRIMEIRO (posts reais com conteúdo escrito, carrosséis, legendas) —
         cliente, competidores, referências internacionais e contas de nicho descobertas por LLM.
      2. Pinterest + buscas web (estética, composição, moodboard) — complementam Instagram.
    O Instagram é SEMPRE executado — não é suplementar. É a fonte primária de posts
    completos com copy/texto/conteúdo, que é o que o designer precisa ver.
    Queries geradas por LLM a partir do brief (em inglês, vocabulário visual/estético).
    """
    nome   = meta.get("nome", "")
    desc   = (meta.get("descricao") or "")[:80]
    brief  = (post_social.get("brief_visual") or "")[:400]
    handle = meta.get("instagram_handle", "").strip()

    is_moda = "Nó" in nome or "noeno" in nome.lower() or "moda" in (desc or "").lower()
    if is_moda:
        segment_kw   = ["baby fashion", "children clothing", "kids wear", "baby clothes aesthetic"]
        unsplash_seg = "children fashion cotton soft minimal"
        fallback_style_kw = [
            "baby clothing flat lay white background", "kids fashion editorial minimal",
            "children clothing product photography", "baby clothes pastel aesthetic",
            "infant wear editorial photography", "baby bodysuit flat lay neutral tones",
            "toddler fashion moodboard pinterest", "baby garment texture cotton close-up",
        ]
    else:
        segment_kw   = ["educational toys", "wooden toys montessori", "kids toys aesthetic"]
        unsplash_seg = "children wooden toys minimal natural"
        fallback_style_kw = [
            "wooden educational toys flat lay", "montessori toys product photography",
            "kids toys minimal white background", "educational toys aesthetic pastel",
            "children play wooden toys lifestyle", "montessori toy close-up texture",
            "kids learning toys editorial photography", "baby toy natural wood minimal",
        ]

    # ── Step 1: LLM generates brief-specific visual queries ──────────────────
    print(f"      🔍 Gerando queries visuais via LLM...")
    llm_queries = _generate_visual_search_queries(meta, post_social, n=20)
    print(f"         {len(llm_queries)} queries geradas (A:escrito + B:visual + C:moodboard): {llm_queries[:3]}...")

    # ── Step 2: Writer-provided queries (from post planning) ─────────────────
    writer_queries = [str(q).strip() for q in (post_social.get("queries_imagens") or []) if str(q).strip()]

    # ── Step 3: Build full query pool ────────────────────────────────────────
    # LLM queries first (most relevant), then writer queries, then segment fallbacks
    all_queries = list(dict.fromkeys(
        llm_queries + writer_queries + fallback_style_kw + segment_kw
    ))
    all_queries = [q for q in all_queries if q and len(q) > 3]

    # Unsplash: use top LLM queries + segment
    unsplash_queries = (llm_queries[:5] + [unsplash_seg])

    # ── Collect helper ────────────────────────────────────────────────────────
    seen = set()
    candidates = []

    def add(c_list, source_tag=""):
        for c in c_list:
            u = c.get("url", "")
            if not u or u in seen:
                continue
            if _is_small_thumbnail(u):
                u = _upgrade_pinterest_url(u)
                if not u:
                    continue
            if _image_url_is_usable(u):
                seen.add(u)
                c_copy = dict(c)
                c_copy["url"] = u
                if source_tag:
                    c_copy["source"] = source_tag
                candidates.append(c_copy)

    def _ig(h, limit=5):
        return _apify_instagram_profile_images(h, max_results=limit)

    # ── SOURCE 1: Instagram (PRIMARY — posts reais com conteúdo, copy, texto) ─
    # Usa UM ÚNICO run em batch do Apify para buscar múltiplas contas de uma só vez.
    # Instagram é a única fonte com posts completos (texto + visual + caption).
    ig_count_before = len(candidates)
    if APIFY_TOKEN:
        print(f"      📸 Instagram (primário — batch de contas nacionais + internacionais)...")
        competitors = meta.get("instagram_competitors") or []
        references  = meta.get("instagram_references") or []

        # Contas de nicho descobertas por LLM (sempre roda — BR + intl + carrosseis/texto)
        niche_accounts = _discover_post_instagram_accounts(meta, post_social, n=20)
        print(f"         {len(niche_accounts)} contas de nicho LLM descobertas")

        # Batch 1: cliente + competidores + referências (contas conhecidas)
        known_accounts = list(dict.fromkeys(
            ([handle] if handle else []) + competitors + references
        ))
        if known_accounts:
            known_posts = _apify_instagram_batch_posts(known_accounts, max_posts_per_profile=8)
            for img in known_posts:
                h_src = (img.get("source") or "").replace("Instagram @", "").replace(" (batch)", "")
                tag = "cliente" if h_src == handle else ("competidor BR" if h_src in competitors else "referência intl")
                img_copy = dict(img)
                img_copy["source"] = f"Instagram @{h_src} ({tag})"
                add([img_copy])

        # Batch 2: contas de nicho LLM (nacionais + internacionais + carrosséis)
        already_fetched = set([handle] + competitors + references)
        niche_new = [a for a in niche_accounts if a not in already_fetched]
        if niche_new:
            niche_posts = _apify_instagram_batch_posts(niche_new, max_posts_per_profile=6)
            for img in niche_posts:
                img_copy = dict(img)
                img_copy["source"] = img_copy.get("source", "Instagram (nicho LLM)")
                add([img_copy])

    ig_count_after = len(candidates)
    print(f"         {ig_count_after - ig_count_before} posts do Instagram adicionados")

    # ── SOURCE 2: Pinterest via Playwright (complementar — moodboard/estética) ─
    print(f"      📌 Pinterest (Playwright)...")
    for q in llm_queries[:10]:
        if len(candidates) >= max_total:
            break
        add(_pinterest_images_playwright(q, max_results=8), f"Pinterest: {q}")

    # ── SOURCE 3: Pexels (professional, curated, high-quality) ───────────────
    if PEXELS_API_KEY:
        print(f"      📷 Pexels...")
        for q in (llm_queries + writer_queries + fallback_style_kw)[:12]:
            if len(candidates) >= max_total:
                break
            add(_pexels_images(q, max_results=6), f"Pexels: {q}")

    # ── SOURCE 4: DuckDuckGo (broad web — Behance/Dribbble/blogs/Instagram posts)
    print(f"      🦆 DuckDuckGo...")
    ddg_queries = (
        llm_queries
        + [f"{q} instagram post" for q in llm_queries[:5]]
        + [f"{q} site:pinterest.com" for q in llm_queries[:4]]
        + [f"{q} site:behance.net" for q in llm_queries[:3]]
    )
    for q in ddg_queries[:20]:
        if len(candidates) >= max_total:
            break
        add(_duckduckgo_images(q, max_results=8), f"DDG: {q}")

    # ── SOURCE 5: Bing + Google (broad visual search) ────────────────────────
    print(f"      🔎 Bing/Google...")
    for q in all_queries[:14]:
        if len(candidates) >= max_total:
            break
        add(_search_images_bing(q, max_results=5), f"Bing: {q}")
        add(_search_images_google(q, max_results=5), f"Google: {q}")

    print(f"      📦 {len(candidates)} candidatos ({ig_count_after - ig_count_before} Instagram + {ig_count_before} outras fontes)")
    return candidates[:max_total]

def _download_image_bytes(url, timeout=12):
    """
    Baixa bytes de uma imagem e retorna (bytes, mime_type).
    Retorna (None, None) se a URL não é acessível ou a imagem é muito pequena/grande.
    """
    try:
        if not _image_url_is_usable(url):
            return None, None
        req = urllib.request.Request(url, headers=BROWSER_HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
            ct   = (resp.headers.get("Content-Type", "") or "").lower()
        if len(data) < 1000 or len(data) > 5_000_000:
            return None, None
        if   "png"  in ct: mime = "image/png"
        elif "webp" in ct: mime = "image/webp"
        elif "gif"  in ct: mime = "image/gif"
        else:              mime = "image/jpeg"
        return data, mime
    except Exception:
        return None, None


def _verify_social_image(meta, post_social, url, image_bytes=None, mime_type=None):
    """
    Usa visão (Claude ou Gemini) para checar se uma imagem é uma referência adequada
    para o moodboard deste post específico — avalia estética, tom emocional e alinhamento
    com o brief visual e a copy.

    Se image_bytes for fornecido, usa esses bytes diretamente (sem re-fetch da URL),
    evitando falhas por expiração de tokens CDN do Instagram.
    Se os bytes não puderem ser obtidos, REJEITA a imagem (fail-closed) — uma imagem
    inacessível não é útil para o designer.
    """
    brief  = (post_social.get("brief_visual") or "")[:700]
    copy   = (post_social.get("copy") or "")[:300]
    nome   = meta.get("nome", "")
    desc   = (meta.get("descricao") or "")[:100]
    titulo = post_social.get("titulo", "")
    angulo = post_social.get("angulo", "")
    tom    = (meta.get("tom_voz") or "")[:120]

    # If no pre-downloaded bytes provided, download now while URL is fresh
    if image_bytes is None:
        image_bytes, mime_type = _download_image_bytes(url)

    # Fail-closed: if image is inaccessible, reject it — a URL we can't load is useless
    if image_bytes is None:
        return {"ok": False, "reason": "imagem inacessível — URL expirada ou CDN bloqueado", "better_query": None}

    prompt = f"""Você é um diretor de arte sênior avaliando se uma imagem serve como REFERÊNCIA INSPIRACIONAL para um post de social media.

MARCA: {nome} — {desc}
TOM DE VOZ: {tom}
POST: "{titulo}"
ÂNGULO: {angulo}

COPY (tom emocional do post):
{copy}

BRIEF VISUAL (o que o designer vai criar):
{brief}

OBJETIVO: O designer precisa de referências que mostrem execução criativa real. Os melhores tipos de referência são:
★ POSTS COM TEXTO/ESCRITA: carrosséis com copy, posts educativos com texto na imagem, quote posts, posts com tipografia, storytelling com slides — ESSES SÃO OS MAIS VALIOSOS pois mostram como combinar visual + escrita
★ POSTS COMPLETOS com composição intencional: lifestyle editorial, flat lay curado, produto em contexto criativo, post de feed com identidade visual clara
★ MOODBOARD ESTÉTICO: paleta, luz, composição inspiradora mesmo sem produto

Avalie em TRÊS dimensões:

1. POST COMPLETO COM VALOR INSPIRACIONAL:
   ✅ APROVÁVEL: post com texto/copy na imagem (carrossel educativo, quote, slide com tipografia) — PRIORIDADE MÁXIMA; post de feed com composição deliberada, flat lay organizado, editorial com direção de arte, produto em contexto criativo
   ❌ REPROVAR: foto de produto isolada em fundo branco sem composição, imagem de estoque genérica sem contexto, thumbnail sem design, wireframe técnico, screenshot de app

2. QUALIDADE E EXECUÇÃO:
   ✅ APROVÁVEL: iluminação cuidada, enquadramento intencional, paleta consistente, tipografia (se houver), acabamento profissional
   ❌ REPROVAR AUTOMATICAMENTE: screenshot de software, meme com watermark, diagrama técnico, selfie casual, qualidade visivelmente baixa

3. ALINHAMENTO INSPIRACIONAL:
   ✅ APROVÁVEL: paleta próxima ao brief, tom emocional alinhado com o ângulo do post, composição ou tipografia que inspire — mesmo que o assunto seja diferente (post de moda adulta pode referenciar moda infantil; post de comida pode referenciar composição de brinquedos)
   ❌ REPROVAR: paleta completamente oposta, tom contraditório, assunto sem nenhuma conexão

REGRA DE DESEMPATE: Se passa em POST COMPLETO + QUALIDADE e tem ao menos ALINHAMENTO PARCIAL, APROVE. Em caso de dúvida, APROVE — uma referência a mais é melhor que uma referência a menos.

Responda APENAS JSON (sem texto fora):
{{"ok": true_ou_false, "reason": "uma frase: o que aparece e por que aprovou/reprovou", "better_query": "sugestão de busca mais específica caso reprove, ou null"}}"""

    resp = call_claude_vision(url, prompt, max_tokens=250, image_bytes=image_bytes, mime_type=mime_type)
    if not resp:
        # Vision API falhou após termos os bytes — rejeita (fail-closed)
        return {"ok": False, "reason": "vision indisponível — imagem rejeitada por segurança", "better_query": None}
    try:
        return _parse_json_response(resp)
    except Exception:
        ok = "true" in resp.lower() and "false" not in resp.lower()
        return {"ok": ok, "reason": resp[:120], "better_query": None}

def _validator_agent_images(meta, post_social):
    """
    Agente Validador (gate final de imagens): revisa cada URL com visão e mantém
    apenas as que são referências adequadas para o brief e tom do post.
    Coleta better_query sugeridas e tenta uma rodada extra de busca se sobrar espaço.
    """
    urls_str = (post_social.get("urls_imagens") or "").strip()
    if not urls_str:
        return post_social

    urls = [m.strip().rstrip(".,);]") for m in re.findall(r"https?://\S+", urls_str)]
    if not urls:
        return post_social

    aprovadas = []
    better_queries = []
    valid_urls = []

    for u in urls:
        if _is_small_thumbnail(u):
            u = _upgrade_pinterest_url(u)
        if not u or _is_small_thumbnail(u):
            continue
        # Pre-download bytes while URL is fresh (avoids CDN token expiry at validation time)
        img_bytes, mime_type = _download_image_bytes(u)
        if img_bytes is None:
            continue  # URL inacessível — pula
        valid_urls.append(u)
        check = _verify_social_image(meta, post_social, u, image_bytes=img_bytes, mime_type=mime_type)
        if check.get("ok"):
            aprovadas.append(u)
        else:
            bq = check.get("better_query")
            if bq and isinstance(bq, str) and bq.strip() and bq.strip().lower() != "null":
                better_queries.append(bq.strip())

    # If we're short on approved images, try better_query suggestions from the vision agent
    if len(aprovadas) < 3 and better_queries:
        seen_extra = set(aprovadas + valid_urls)
        for q in better_queries[:3]:
            if len(aprovadas) >= 4:
                break
            for src_fn in [_pinterest_images, _duckduckgo_images]:
                try:
                    extras = src_fn(q, max_results=6)
                except Exception:
                    extras = []
                for c in extras:
                    u = c.get("url", "")
                    if not u or u in seen_extra:
                        continue
                    if _is_small_thumbnail(u):
                        u = _upgrade_pinterest_url(u)
                    if not u or not _image_url_is_usable(u):
                        continue
                    seen_extra.add(u)
                    img_bytes, mime_type = _download_image_bytes(u)
                    if img_bytes is None:
                        continue
                    check = _verify_social_image(meta, post_social, u, image_bytes=img_bytes, mime_type=mime_type)
                    if check.get("ok"):
                        aprovadas.append(u)
                        if len(aprovadas) >= 4:
                            break
                if len(aprovadas) >= 4:
                    break

    # Sem fallback cego: referências erradas prejudicam o designer mais do que nenhuma referência.
    post_social["urls_imagens"] = "\n".join(aprovadas) if aprovadas else ""
    return post_social


def _brief_qa_agent(meta, post_social):
    """
    Agente Brief QA: valida que a saída do Writer está completa e acionável.
    Verifica as 3 camadas do brief, queries_imagens e legendas.
    As 3 camadas obrigatórias são:
      1. DIREÇÃO DE ARTE — dimensões, estilo de fotografia, paleta/composição
      2. PERFIS REFERÊNCIA — contas (@handles) com posts inspiracionais completos
      3. BRIEFING DESIGNER — instruções técnicas acionáveis para execução
    Retorna (ok: bool, issues: list, post_social: dict com correções se possível).
    """
    brief = (post_social.get("brief_visual") or "").strip()
    copy = (post_social.get("copy") or "").strip()
    queries = post_social.get("queries_imagens") or []
    copy_opcoes = post_social.get("copy_opcoes") or ""

    issues = []
    if not brief or len(brief) < 100:
        issues.append("Brief visual muito curto ou vazio")
    if not copy and not copy_opcoes:
        issues.append("Nenhuma legenda fornecida")
    elif _looks_incomplete_text(copy):
        issues.append("Copy possivelmente incompleta/cortada")
    if not isinstance(queries, list) or len(queries) < 2:
        issues.append("Faltam queries de busca de imagem (mínimo 2)")

    # ── Camada 1: DIREÇÃO DE ARTE ────────────────────────────────────────────
    has_dims = any(x in brief.lower() for x in ("1080", "dimensão", "tamanho", "px", "1:1", "4:5", "9:16"))
    has_estilo = any(x in brief.lower() for x in ("estilo", "flat lay", "editorial", "lifestyle", "fotografia"))
    has_disposicao = any(x in brief.lower() for x in ("composição", "disposição", "layout", "paleta", "elementos"))
    if not has_dims:
        issues.append("Camada 1 (Direção de Arte): brief sem dimensões (ex: 1080x1080, 1:1)")
    if not has_estilo:
        issues.append("Camada 1 (Direção de Arte): brief sem estilo de fotografia (flat lay, editorial, etc)")
    if not has_disposicao:
        issues.append("Camada 1 (Direção de Arte): brief sem disposição/composição dos elementos")

    # ── Camada 2: PERFIS REFERÊNCIA — posts completos e inspiracionais ───────
    has_perfis = "@" in brief or "perfil" in brief.lower() or "referência" in brief.lower()
    # Referências devem apontar para posts completos/inspiracionais (não imagens soltas)
    has_post_refs = (
        "post" in brief.lower()
        or "feed" in brief.lower()
        or "inspirac" in brief.lower()
        or "instagram" in brief.lower()
        or "@" in brief
    )
    if not has_perfis:
        issues.append("Camada 2 (Perfis Referência): brief sem perfis de referência (@perfis)")
    if not has_post_refs:
        issues.append("Camada 2 (Perfis Referência): referências devem apontar para posts completos/inspiracionais, não imagens soltas")

    # ── Camada 3: BRIEFING DESIGNER ──────────────────────────────────────────
    has_briefing = "designer" in brief.lower() or "briefing" in brief.lower() or "execut" in brief.lower()
    if not has_briefing:
        issues.append("Camada 3 (Briefing Designer): brief sem instruções técnicas para o designer")

    if not issues:
        return (True, [], post_social)

    prompt = f"""Você é um QA de conteúdo. O Writer entregou um post com estes problemas: {issues}

As 3 camadas obrigatórias do brief_visual são:
  CAMADA 1 — DIREÇÃO DE ARTE: dimensões (ex: 1080x1080 px), estilo de fotografia (flat lay/editorial/lifestyle), paleta e composição
  CAMADA 2 — PERFIS REFERÊNCIA: handles (@perfil1 @perfil2) com posts completos e inspiracionais — NÃO imagens soltas
  CAMADA 3 — BRIEFING DESIGNER: instruções técnicas claras e acionáveis para execução

POST: {post_social.get('titulo', '')} | Cliente: {meta.get('nome', '')}
BRIEF (truncado): {brief[:600]}...
COPY (truncado): {copy[:300]}...
QUERIES: {queries}

Se puder corrigir rapidamente, retorne um JSON com as correções: {{"copy":"...", "brief_visual": "...", "queries_imagens": [...]}}.
Se não for possível corrigir sem reescrever tudo, retorne {{"ok": false, "reason": "..."}}.
Responda APENAS JSON, sem markdown."""
    try:
        resp = call_claude(prompt, max_tokens=1500)
        data = _parse_json_response(resp)
        if data.get("ok") is False:
            return (False, issues, post_social)
        if data.get("brief_visual"):
            post_social["brief_visual"] = data["brief_visual"]
        if data.get("copy"):
            post_social["copy"] = str(data["copy"]).strip()
        if data.get("queries_imagens"):
            post_social["queries_imagens"] = data["queries_imagens"][:8]
        return (True, [], post_social)
    except Exception:
        return (False, issues, post_social)


def _copy_editor_agent(meta, post_social):
    """
    Agente Copy Editor: revisa tone, hook, CTA, hashtags. Proíbe conteúdo genérico.
    Retorna post_social com copy e hashtags possivelmente melhorados.
    """
    copy = (post_social.get("copy") or "").strip()
    hashtags = (post_social.get("hashtags") or "").strip()
    if not copy:
        return post_social

    forbidden = ["5 dicas", "5 benefícios", "você sabia que", "você sabia"]
    if any(f in copy.lower() for f in forbidden):
        prompt = f"""A legenda contém frases proibidas (conteúdo de performance genérico).
Reescreva a legenda mantendo a mensagem mas com ângulo diferente.
Tom da marca: {meta.get('tom_voz', '')}
Legenda atual: {copy[:500]}
Retorne APENAS a nova legenda (texto puro, sem JSON)."""
        try:
            nova = call_claude(prompt, max_tokens=800).strip().strip('"')
            if nova and len(nova) > 50:
                post_social["copy"] = nova
        except Exception:
            pass

    return post_social


def _soften_unverifiable_claims(meta, post_social, issue_text=""):
    """Reescreve a copy removendo claims absolutos/difíceis de provar."""
    copy = (post_social.get("copy") or "").strip()
    if not copy:
        return post_social
    prompt = f"""Reescreva a legenda abaixo removendo claims que não podem ser provados.
Mantenha o mesmo tema, tom e CTA.

Marca: {meta.get('nome', '')}
Tom de voz: {meta.get('tom_voz', '')}
Issue detectada: {issue_text}
Legenda atual:
{copy[:900]}

Regras:
- Evite absolutos como "o melhor", "garante", "comprovadamente", "sempre", "nunca".
- Prefira linguagem provável/experiencial.
- Responda APENAS com a nova legenda (texto puro)."""
    try:
        nova = call_claude(prompt, max_tokens=700).strip().strip('"')
        if nova and len(nova) > 60:
            post_social["copy"] = nova
    except Exception:
        pass
    return post_social


def _consistency_agent(post_social, history_text, cliente):
    """
    Agente Consistência: verifica se o post não repete ou contradiz o histórico.
    Retorna (ok: bool, warning: str ou None).
    """
    if not history_text or cliente not in history_text:
        return (True, None)

    titulo = post_social.get("titulo", "")
    angulo = post_social.get("angulo", "") if "angulo" in post_social else ""

    prompt = f"""Histórico recente do cliente {cliente}:
{history_text[:1500]}

Novo post proposto: "{titulo}" — {angulo}

O tema/ângulo deste post repete algo muito similar no histórico? 
Responda APENAS JSON: {{"repetido": true ou false, "similar_a": "título do post similar ou null"}}"""
    try:
        resp = call_claude(prompt, max_tokens=200)
        data = _parse_json_response(resp)
        if data.get("repetido"):
            return (False, f"Possível repetição de: {data.get('similar_a', 'post anterior')}")
    except Exception:
        pass
    return (True, None)


def _trend_sensitivity_agent(meta, post_social):
    """
    Agente Trend/Sensitivity: checagem de brand safety e sensibilidade.
    Retorna (safe: bool, issues: list).
    """
    copy = (post_social.get("copy") or "")[:500]
    titulo = post_social.get("titulo", "")
    brief = (post_social.get("brief_visual") or "")[:400]

    prompt = f"""Segmento: materno-infantil (moda infantil, brinquedos). Marca: {meta.get('nome', '')}

Post: "{titulo}"
Copy: {copy[:400]}
Brief: {brief[:300]}

Há risco de: sensibilidade cultural, controversa, data delicada, claim que não pode ser provado?
Responda APENAS JSON: {{"safe": true ou false, "issues": ["issue1", "issue2"] ou []}}"""
    try:
        resp = call_claude(prompt, max_tokens=300)
        data = _parse_json_response(resp)
        if not data.get("safe"):
            return (False, data.get("issues", []))
    except Exception:
        pass
    return (True, [])


def _creative_director_agent(meta, post_social):
    """
    Agente Creative Director: gate final. Revisa copy + brief + imagens em conjunto.
    Só aprova se tudo fizer sentido. Retorna (approve: bool, feedback: str).
    """
    copy = (post_social.get("copy") or "")[:2000]
    brief = (post_social.get("brief_visual") or "")[:1500]
    urls = [u for u in (post_social.get("urls_imagens") or "").strip().splitlines() if u.strip()]
    n_imgs = len(urls)
    refs_preview = "\n".join(f"- {u}" for u in urls[:3]) if urls else "(sem URLs)"

    prompt = f"""Você é o diretor de criação. Revise este post antes de ir para o cliente.

MARCA: {meta.get('nome', '')} | Tom: {meta.get('tom_voz', '')[:150]}
TÍTULO: {post_social.get('titulo', '')}
COPY COMPLETA:
{copy}

BRIEF VISUAL COMPLETO:
{brief}

REFERÊNCIAS: {n_imgs} imagem(ns) listadas para moodboard.
URLS (amostra): {refs_preview}

Avalie: a copy faz sentido com o brief? O brief é acionável para um designer?

Regras de decisão (SIGA RIGOROSAMENTE):
- APROVE se a copy estiver completa e o brief contiver dimensões, estilo e disposição.
- NÃO reprove por URLs inacessíveis ou indisponíveis — isso é esperado.
- NÃO reprove por "referências não anexadas" se n_imgs >= 1.
- NÃO reprove por claims suaves ou estilo de linguagem — apenas por conteúdo genuinamente ofensivo.
- Reprove SOMENTE se: (a) copy claramente cortada/incompleta, OU (b) brief completamente ausente/ilegível.
- Em caso de dúvida, APROVE. É melhor aprovar um post imperfeito do que bloquear bom conteúdo.

Responda APENAS JSON: {{"approve": true ou false, "feedback": "uma frase objetiva explicando"}}"""
    try:
        resp = call_claude(prompt, max_tokens=300)
        data = _parse_json_response(resp)
        return (data.get("approve", True), data.get("feedback", ""))
    except Exception:
        return (True, "")


def _looks_incomplete_text(text):
    """Heurística simples para detectar texto cortado ou placeholder."""
    t = (text or "").strip()
    if not t:
        return True
    low = t.lower()
    if low in {"...", "copy", "copy_narrativa", "copy_estrategica", "copy_empatica"}:
        return True
    if len(t) < 80:
        return True
    if t.endswith((":", "-", "—", ",", "(", "[", "{", "/", "…")):
        return True
    return False


def _repair_post_social(meta, post_social, feedback_hint=""):
    """
    Tenta corrigir copy/brief quando o gate final reprova por incompletude.
    """
    copy_atual = (post_social.get("copy") or "").strip()
    brief_atual = (post_social.get("brief_visual") or "").strip()

    prompt = f"""Você é um redator sênior. O diretor de criação rejeitou o post abaixo.
Reescreva os campos problemáticos para que o post seja aprovado.

MARCA: {meta.get('nome', '')} | Tom: {meta.get('tom_voz', '')[:200]}
FEEDBACK DO DIRETOR: {feedback_hint}

COPY ATUAL:
{copy_atual}

BRIEF VISUAL ATUAL:
{brief_atual}

REGRAS OBRIGATÓRIAS:
1. Não mude o tema/título.
2. Se a copy estiver cortada, incompleta ou terminar no meio de uma frase — reescreva-a INTEIRA do zero. Mínimo 150 caracteres, termine SEMPRE com CTA claro.
3. O brief_visual DEVE ter as 3 CAMADAS completas:
   CAMADA 1 — DIREÇÃO DE ARTE: DIMENSÕES (ex: 1080x1080 px), ESTILO (flat lay / editorial / lifestyle), DISPOSIÇÃO (composição e paleta)
   CAMADA 2 — PERFIS REFERÊNCIA: handles (@perfil1 @perfil2) com posts completos e inspiracionais — referencie posts reais, não imagens soltas
   CAMADA 3 — BRIEFING DESIGNER: instruções técnicas claras e acionáveis para execução
   Mínimo 300 caracteres.
4. Seja específico e acionável. Vago = será rejeitado novamente.
5. Use \\n para quebras — nunca newlines literais no JSON.

Retorne APENAS JSON (sem markdown, sem explicações):
{{"copy": "legenda completa...", "brief_visual": "brief completo...", "queries_imagens": ["query1", "query2", "query3", "query4"], "hashtags": "#tag1 #tag2 ..."}}"""
    try:
        resp = call_claude(prompt, max_tokens=2500)
        data = _parse_json_response(resp)
        if isinstance(data, dict):
            if data.get("copy") and len(str(data["copy"]).strip()) > 50:
                post_social["copy"] = str(data["copy"]).strip()
            if data.get("brief_visual") and len(str(data["brief_visual"]).strip()) > 100:
                post_social["brief_visual"] = str(data["brief_visual"]).strip()
            if isinstance(data.get("queries_imagens"), list):
                post_social["queries_imagens"] = [str(q).strip() for q in data["queries_imagens"] if str(q).strip()][:8]
            if data.get("hashtags"):
                post_social["hashtags"] = str(data["hashtags"]).strip()
    except Exception:
        pass
    return post_social


def _auto_image_refs_for_social(meta, post_social, max_images=4, exclude_urls=None):
    """
    Agente Coletor + Validador: reúne imagens de múltiplas fontes (Instagram, Pinterest,
    DuckDuckGo, Google, Bing, Unsplash) e filtra com visão.
    Depois o Agente Validador faz revisão final para garantir alinhamento.
    exclude_urls: set of fingerprints (or raw URLs) already used by previous posts in this run.
    """
    existing = (post_social.get("urls_imagens") or "").strip()
    if existing:
        return post_social

    # Accept either raw URLs or pre-computed fingerprints.
    # If a value already looks like a fingerprint (starts with "ig:" or "pin:") use it
    # directly; otherwise compute the fingerprint from the URL.
    excluded_fps = set()
    for v in (exclude_urls or []):
        if v:
            excluded_fps.add(v if (v.startswith("ig:") or v.startswith("pin:")) else _image_fingerprint(v))

    # Coletor: múltiplas fontes — gather large pool; Instagram posts + Pinterest + web
    candidates = _gather_social_images(meta, post_social, max_total=max(120, max_images * 15))
    urls = [
        c.get("url") for c in candidates
        if c.get("url") and _image_fingerprint(c.get("url")) not in excluded_fps
    ]

    if urls:
        # Validador visual: SEMPRE roda — só imagens aprovadas por um diretor de arte
        # Bytes são baixados IMEDIATAMENTE (enquanto URL ainda é fresca) e passados para o
        # validador, evitando falhas silenciosas por expiração de tokens CDN do Instagram.
        aprovadas = []
        better_queries = []

        for u in urls:
            img_bytes, mime_type = _download_image_bytes(u)
            if img_bytes is None:
                # URL inacessível — pula sem contar como aprovada
                continue
            check = _verify_social_image(meta, post_social, u, image_bytes=img_bytes, mime_type=mime_type)
            if check.get("ok"):
                aprovadas.append(u)
            else:
                bq = check.get("better_query")
                if bq and isinstance(bq, str) and bq.strip().lower() not in ("null", ""):
                    better_queries.append(bq.strip())
            if len(aprovadas) >= max_images:
                break

        # Auto-correção: novas buscas com better_query (Pinterest + DuckDuckGo)
        if len(aprovadas) < max_images and better_queries:
            seen = set(urls)
            for q in better_queries[:3]:
                if len(aprovadas) >= max_images:
                    break
                for src in [_pinterest_images, _duckduckgo_images]:
                    try:
                        imgs = src(q, max_results=6)
                    except Exception:
                        imgs = []
                    for c in imgs:
                        u = c.get("url") or c.get("image") or c.get("thumbnail") or ""
                        if not u or u in seen or not _image_url_is_usable(u):
                            continue
                        seen.add(u)
                        img_bytes, mime_type = _download_image_bytes(u)
                        if img_bytes is None:
                            continue
                        check = _verify_social_image(meta, post_social, u, image_bytes=img_bytes, mime_type=mime_type)
                        if check.get("ok"):
                            aprovadas.append(u)
                            if len(aprovadas) >= max_images:
                                break
                    if len(aprovadas) >= max_images:
                        break

        # Sem fallback cego: referências erradas são piores que nenhuma referência.
        # O brief visual já documenta o que o designer precisa criar.
        final_urls = aprovadas
    else:
        final_urls = []

    # Rejeitar thumbnails pequenos; garantir URLs em tamanho útil para o designer
    clean_urls = []
    for u in final_urls:
        if _is_small_thumbnail(u):
            u = _upgrade_pinterest_url(u)
        if u and not _is_small_thumbnail(u):
            clean_urls.append(u)

    if clean_urls:
        post_social["urls_imagens"] = "\n".join(clean_urls)

    return post_social

def _search_images_bing(query, max_results=12):
    """
    Use Playwright to search Bing Images like a real browser would.
    Extracts full-size image URLs from the JSON metadata Bing embeds per result tile.
    Falls back silently if Playwright is unavailable.
    """
    try:
        from playwright.sync_api import sync_playwright
        results = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_extra_http_headers({
                "User-Agent": BROWSER_HEADERS["User-Agent"],
                "Accept-Language": "en-US,en;q=0.9",
            })
            page.goto(
                f"https://www.bing.com/images/search?q={urllib.parse.quote(query)}&form=HDRSC2&first=1",
                wait_until="domcontentloaded", timeout=20000
            )
            page.wait_for_timeout(2500)
            raw = page.evaluate("""() => {
                const out = [];
                document.querySelectorAll('a.iusc').forEach(a => {
                    try {
                        const m = JSON.parse(a.getAttribute('m') || '{}');
                        if (m.murl) out.push({url: m.murl, title: m.t || ''});
                    } catch(e) {}
                });
                return out.slice(0, 20);
            }""")
            browser.close()
        for r in raw:
            url = r.get("url", "")
            if url and _image_url_is_usable(url):
                results.append({
                    "url": url,
                    "title": (r.get("title") or query)[:100],
                    "article_url": "",
                    "source": f"Bing: {query[:35]}",
                    "context": r.get("title", query)[:200]
                })
                if len(results) >= max_results:
                    break
        return results
    except Exception:
        return []

def _search_images_google(query, max_results=10):
    """
    Use Playwright to search Google Images like a human would.
    Extracts image URLs from Google's rendered results.
    """
    try:
        from playwright.sync_api import sync_playwright
        results = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_extra_http_headers({
                "User-Agent": BROWSER_HEADERS["User-Agent"],
                "Accept-Language": "en-US,en;q=0.9",
            })
            page.goto(
                f"https://www.google.com/search?q={urllib.parse.quote(query)}&tbm=isch&safe=off",
                wait_until="domcontentloaded", timeout=20000
            )
            page.wait_for_timeout(2000)
            # Scroll once to trigger lazy loading
            page.evaluate("window.scrollBy(0, 800)")
            page.wait_for_timeout(1500)
            raw = page.evaluate("""() => {
                const out = [];
                // Google embeds full URLs in data-iurl and data-ou attributes
                document.querySelectorAll('[data-iurl], [data-ou]').forEach(el => {
                    const url = el.getAttribute('data-iurl') || el.getAttribute('data-ou') || '';
                    const alt = el.getAttribute('alt') || el.getAttribute('aria-label') || '';
                    if (url && url.startsWith('http')) out.push({url, title: alt});
                });
                // Fallback: img tags with full-size src
                if (out.length < 5) {
                    document.querySelectorAll('img[src]').forEach(img => {
                        const src = img.src || '';
                        if (src.startsWith('http') && src.length > 80
                            && !src.includes('gstatic.com/images/branding')
                            && !src.includes('google.com/logos')) {
                            out.push({url: src, title: img.alt || ''});
                        }
                    });
                }
                return out.slice(0, 30);
            }""")
            browser.close()
        for r in raw:
            url = r.get("url", "")
            if url and _image_url_is_usable(url):
                results.append({
                    "url": url,
                    "title": (r.get("title") or query)[:100],
                    "article_url": "",
                    "source": f"Google: {query[:35]}",
                    "context": r.get("title", query)[:200]
                })
                if len(results) >= max_results:
                    break
        return results
    except Exception:
        return []

def _image_block(url, caption):
    if not _image_url_is_usable(url):
        raise ValueError(f"Unusable image URL: {url}")
    return {
        "object": "block",
        "type":   "image",
        "image": {
            "type":     "external",
            "external": {"url": url},
            "caption":  [{"type": "text", "text": {"content": (caption or "")[:2000]}}]
        }
    }

def _pick_best_image_for_post(post, candidate_images):
    """Pick best real image by keyword overlap with title/tags/summary."""
    text = " ".join([
        post.get("title", ""),
        post.get("summary", ""),
        " ".join(post.get("topic_tags", [])),
    ]).lower()
    stop = {"the", "and", "for", "with", "that", "this", "from", "into", "your", "outsystems"}
    tokens = [
        t.strip(string.punctuation) for t in text.split()
        if len(t.strip(string.punctuation)) >= 4 and t.strip(string.punctuation) not in stop
    ]
    if not candidate_images:
        return None

    best = None
    best_score = -1
    for c in candidate_images:
        hay = " ".join([
            c.get("title", ""),
            c.get("context", ""),
            c.get("source", ""),
            c.get("article_url", ""),
        ]).lower()
        score = sum(1 for t in tokens if t in hay)
        # Prefer OutSystems-owned sources on tie
        if "outsystems" in hay:
            score += 0.5
        if score > best_score:
            best_score = score
            best = c
    return best

def collect_real_images(context=""):
    """
    Collect real images from multiple sources: RSS, Playwright scraping, DuckDuckGo, AI-suggested queries.
    Returns list of {url, title, article_url, source, context} for the image curation agent.
    """
    print("🖼️  Collecting real images (RSS, Playwright, DuckDuckGo, AI)...")
    candidates = []
    seen_urls = set()

    def add(c_list):
        for c in c_list:
            u = c.get("url", "")
            if u and u not in seen_urls:
                seen_urls.add(u)
                candidates.append(c)

    # 1. OutSystems Blog RSS
    raw = fetch_raw("https://www.outsystems.com/blog/rss-feed/")
    if raw:
        rss_cands = _rss_to_candidates(raw)
        add(rss_cands)
        if rss_cands:
            print(f"     ✅ Blog RSS: {len(rss_cands)} images")

    # 2. Known OutSystems pages with screenshots (Data Fabric, etc.)
    KNOWN_PAGES = [
        "https://www.outsystems.com/product-updates/introducing-odc-data-fabric-connector-for-o11/",
        "https://www.outsystems.com/product-updates/odc-data-fabric/",
        "https://www.outsystems.com/low-code-platform/data-fabric/",
        "https://www.outsystems.com/product-updates/odc-semantic-search-beta/",
        "https://www.outsystems.com/product-updates/agent-guardrails-beta/",
        "https://www.outsystems.com/product-updates/database-event-triggers/",
        "https://www.outsystems.com/product-updates/odc-maintenance-operation-scheduling/",
    ]
    known_count = 0
    for page_url in KNOWN_PAGES:
        page_raw = fetch_raw(page_url)
        if page_raw:
            title_m = re.search(r"<title[^>]*>([^<]+)</title>", page_raw)
            hint = title_m.group(1)[:80] if title_m else page_url.split("/")[-2]
            imgs = _extract_images_from_html(page_raw, page_url, "OutSystems", hint)
            known_count += len(imgs)
            add(imgs)
    if known_count:
        print(f"     ✅ Known pages (Data Fabric, etc.): {known_count} images")

    # 3. Product updates page — scrape img tags
    raw = fetch_raw("https://www.outsystems.com/product-updates/")
    if raw:
        imgs = _extract_images_from_html(raw, "https://www.outsystems.com/product-updates/", "Product Updates")
        add(imgs)
        if imgs:
            print(f"     ✅ Product updates page: {len(imgs)} images")

    # 4. Release detail pages — find links, scrape more for images
    if raw:
        for m in re.finditer(r'href=["\'](/product-updates/[a-z0-9-]+/?)["\']', raw):
            path = m.group(1)
            if path and path != "/product-updates/":
                page_url = "https://www.outsystems.com" + path if path.startswith("/") else path
                page_raw = fetch_raw(page_url)
                if page_raw:
                    title = re.search(r"<title[^>]*>([^<]+)</title>", page_raw)
                    hint = title.group(1)[:80] if title else path
                    imgs = _extract_images_from_html(page_raw, page_url, "Product Update", hint)
                    add(imgs)
                if len(candidates) >= 50:
                    break
    if len([x for x in candidates if x.get("source") == "Product Update"]) > 0:
        print(f"     ✅ Release pages: scraped for images")

    # 5. Success / release notes
    raw = fetch_raw("https://success.outsystems.com/support/release_notes/outsystems_developer_cloud_releases/outsystems_developer_cloud/")
    if raw:
        imgs = _extract_images_from_html(raw, "https://success.outsystems.com/", "ODC Release Notes")
        add(imgs)
        if imgs:
            print(f"     ✅ ODC Release Notes: {len(imgs)} images")

    # 6. DuckDuckGo — generic baseline queries (targeted queries happen in Phase 3/4)
    queries = [
        "OutSystems ODC platform screenshot",
        "OutSystems low-code developer cloud 2025",
        "OutSystems ODC architecture diagram",
        "OutSystems platform integration screenshot",
    ]
    for q in queries:
        if len(candidates) >= 40:
            break
        imgs = _duckduckgo_images(q, max_results=12)
        add(imgs)
        if imgs:
            print(f"     ✅ DuckDuckGo \"{q[:40]}\": +{len(imgs)} images")

    if not candidates:
        print("     ⚠️  No images found from any source.")

    print(f"     📦 Total: {len(candidates)} candidate images")
    return candidates[:50]

# ─────────────────────────────────────────────
# STEP 2: Multi-agent pipeline — Plan → Write → Validate → Review → Fix
# ─────────────────────────────────────────────

# LLM: Anthropic Claude (se set) > Groq > Gemini
GEMINI_MODEL = "gemini-2.5-pro"
GEMINI_PRO_MODEL = "gemini-2.5-pro"
GROQ_MODEL = "llama-3.3-70b-versatile"
CLAUDE_MODEL = "claude-sonnet-4-5"

def call_claude(prompt, max_tokens=16000):
    """Chama o LLM — prioridade: Anthropic Claude (se set) > Groq > Gemini."""
    if ANTHROPIC_API_KEY:
        try:
            return _call_anthropic(prompt, max_tokens)
        except Exception:
            if GROQ_API_KEY:
                try:
                    return _call_groq(prompt, max_tokens)
                except Exception:
                    pass
            if GEMINI_API_KEY:
                try:
                    return _call_gemini(prompt, max_tokens)
                except Exception:
                    pass
            raise
    if GROQ_API_KEY:
        try:
            return _call_groq(prompt, max_tokens)
        except Exception:
            if GEMINI_API_KEY:
                try:
                    return _call_gemini(prompt, max_tokens)
                except Exception:
                    pass
            raise
    if GEMINI_API_KEY:
        return _call_gemini(prompt, max_tokens)
    return _call_anthropic(prompt, max_tokens)

def _call_gemini(prompt, max_tokens):
    """Google Gemini — melhor qualidade no tier gratuito. Retry em 503, fallback para 2.0-flash."""
    import time
    for model in [GEMINI_MODEL, "gemini-2.0-flash"]:
        for retry in range(2):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
            payload = json.dumps({
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.7}
            }).encode("utf-8")
            req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = json.loads(resp.read())
                    cands = data.get("candidates", [])
                    if not cands:
                        raise Exception("Gemini: nenhum candidato na resposta")
                    parts = cands[0].get("content", {}).get("parts", [])
                    if not parts:
                        raise Exception("Gemini: resposta vazia")
                    return parts[0].get("text", "")
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="ignore")
                if e.code == 503 and retry < 1:
                    time.sleep(3)
                    continue
                if e.code == 503:
                    break
                raise Exception(f"Gemini API HTTP {e.code}: {body[:800]}")
    raise Exception("Gemini: modelo indisponível (503). Tente novamente em alguns minutos.")

def _call_groq(prompt, max_tokens):
    """Usa o pacote oficial groq (pip3 install groq) — evita bloqueio Cloudflare 1010."""
    try:
        from groq import Groq
        client = Groq(api_key=GROQ_API_KEY)
        resp = client.chat.completions.create(
            model=GROQ_MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=max_tokens,
        )
        return resp.choices[0].message.content
    except ImportError:
        pass
    # Fallback: urllib (pode dar 403 em algumas redes — instale groq para evitar)
    url = "https://api.groq.com/openai/v1/chat/completions"
    payload = json.dumps({
        "model": GROQ_MODEL,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}]
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {GROQ_API_KEY}",
    })
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read())
            return data["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise Exception(f"Groq API HTTP {e.code}: {body[:800]}")

def _call_anthropic(prompt, max_tokens):
    url = "https://api.anthropic.com/v1/messages"
    models = [CLAUDE_MODEL, "claude-sonnet-4-20250514", "claude-3-5-sonnet-v2"]
    last_err = None
    for model in models:
        payload = json.dumps({
            "model": model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}]
        }).encode("utf-8")
        req = urllib.request.Request(url, data=payload, method="POST", headers={
            "Content-Type": "application/json",
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01"
        })
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                return json.loads(resp.read())["content"][0]["text"]
        except urllib.error.HTTPError as e:
            last_err = f"Anthropic API HTTP {e.code}: {(e.read().decode('utf-8', errors='ignore'))[:400]}"
            if e.code == 404:
                continue
            raise Exception(last_err)
    raise Exception(last_err or "Anthropic: modelo não encontrado")

def _call_gemini_vision(b64_data, mime_type, text_prompt, max_tokens):
    """Gemini vision — multimodal nativo. Returns None on any error (caller should fallback)."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    payload = json.dumps({
        "contents": [{
            "parts": [
                {"text": text_prompt},
                {"inline_data": {"mime_type": mime_type, "data": b64_data}}
            ]
        }],
        "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.2}
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.loads(resp.read())
            cands = data.get("candidates", [])
            if not cands:
                return None
            parts = cands[0].get("content", {}).get("parts", [])
            if not parts:
                return None
            return parts[0].get("text", "").strip()
    except Exception:
        return None


def _call_anthropic_vision(b64_data, mime_type, text_prompt, max_tokens):
    """Claude Anthropic vision — fallback when Gemini is unavailable/rate-limited."""
    import base64
    content = [
        {"type": "text",  "text": text_prompt},
        {"type": "image", "source": {"type": "base64", "media_type": mime_type, "data": b64_data}}
    ]
    payload = json.dumps({
        "model": CLAUDE_MODEL,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": content}]
    }).encode("utf-8")
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=payload, method="POST", headers={
        "Content-Type": "application/json",
        "x-api-key":    ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01"
    })
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            out = json.loads(resp.read())
        return (out.get("content", [{}])[0].get("text", "") or "").strip()
    except Exception:
        return None

def call_claude_vision(image_url, text_prompt, max_tokens=300, image_bytes=None, mime_type=None):
    """
    Envia imagem + texto para validação visual.
    Usa Gemini se GEMINI_API_KEY; senão Anthropic.
    Aceita image_bytes pré-baixados para evitar problemas de expiração de URL.
    """
    try:
        import base64
        if image_bytes is not None:
            # Use pre-downloaded bytes directly — no re-fetch needed
            img_data = image_bytes
            mime     = mime_type or "image/jpeg"
        else:
            if not _image_url_is_usable(image_url):
                return None
            req = urllib.request.Request(image_url, headers=BROWSER_HEADERS)
            with urllib.request.urlopen(req, timeout=12) as resp:
                img_data = resp.read()
                ct = (resp.headers.get("Content-Type", "") or "").lower()
            if   "png"  in ct: mime = "image/png"
            elif "webp" in ct: mime = "image/webp"
            elif "gif"  in ct: mime = "image/gif"
            else:              mime = "image/jpeg"
        if len(img_data) > 5_000_000 or len(img_data) < 1000:
            return None
        b64 = base64.standard_b64encode(img_data).decode("ascii")

        # Try Gemini first (faster/cheaper); fall back to Claude Anthropic on any failure
        if GEMINI_API_KEY:
            result = _call_gemini_vision(b64, mime, text_prompt, max_tokens)
            if result:
                return result
            # Gemini failed (quota exceeded, unavailable, etc.) — fall through to Claude

        return _call_anthropic_vision(b64, mime, text_prompt, max_tokens)
    except Exception:
        return None

def _parse_json_response(raw):
    """
    Strip markdown fences and parse JSON.
    Includes error recovery for the most common issue: literal newlines inside
    JSON string values (e.g. code snippets Claude puts in paragraph content).
    """
    raw = raw.strip()
    # Strip markdown fences
    if raw.startswith("```"):
        parts = raw.split("```")
        for part in parts[1:]:
            if part.startswith("json"):
                part = part[4:]
            part = part.strip()
            if part:
                raw = part
                break
    raw = raw.strip()

    # Try direct parse
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # Recovery: fix unescaped newlines inside JSON string values
    # Replace literal \n within quoted strings with \\n
    try:
        fixed = re.sub(
            r'"((?:[^"\\]|\\.)*)"',
            lambda m: '"' + m.group(1).replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t') + '"',
            raw,
            flags=re.DOTALL
        )
        return json.loads(fixed)
    except Exception:
        pass

    # Last resort: find outermost [ ] or { } and try.
    # Try whichever bracket appears FIRST in the raw text so that arrays like
    # [{"k":"v"}, ...] are not accidentally reduced to the first {…} object.
    pos_bracket = raw.find('[')
    pos_brace   = raw.find('{')
    if pos_bracket != -1 and (pos_brace == -1 or pos_bracket < pos_brace):
        bracket_order = [('[', ']'), ('{', '}')]
    else:
        bracket_order = [('{', '}'), ('[', ']')]
    for sc, ec in bracket_order:
        start = raw.find(sc)
        if start == -1:
            continue
        depth = 0
        for i, ch in enumerate(raw[start:], start):
            if ch == sc:    depth += 1
            elif ch == ec:  depth -= 1
            if depth == 0:
                try:
                    return json.loads(raw[start:i+1])
                except json.JSONDecodeError:
                    # Truncated? Append closing braces
                    snippet = raw[start:i+1]
                    for _ in range(max(0, snippet.count('{') - snippet.count('}'))):
                        snippet += '}'
                    for _ in range(max(0, snippet.count('[') - snippet.count(']'))):
                        snippet += ']'
                    try:
                        return json.loads(snippet)
                    except Exception:
                        pass
                except Exception:
                    pass
                break

    raise ValueError(f"Could not parse JSON from Claude response (first 200 chars): {raw[:200]}")

# ── Agent 1: Planner ────────────────────────────────────────────────────────

def plan_posts(context):
    """
    Agent 1 — Claude decides 3 post topics, angles, and outlines.
    Does NOT pre-decide images: the writer agent decides what visuals are needed
    based on what it actually writes, so images always match content.
    """
    print("🗺️  Agent 1 (Planner): deciding 3 post topics + outlines...")
    week_str = datetime.now().strftime("%B %d, %Y")

    all_failed = context.count("[Could not fetch") >= 3
    if all_failed:
        context_note = f"No live web content available this week ({week_str}). Use your deep OutSystems knowledge for timely topics: ODC adoption, O11→ODC migration, AI agents, performance, integrations."
    else:
        context_note = f"Fresh OutSystems content — week of {week_str}:\n{context[:6000]}"

    prompt = f"""
{VOICE_GUIDE}

You are planning 3 blog posts. Current OutSystems context:

{context_note}

Return a JSON array of exactly 3 post plans. Each plan:

- "title": string — compelling, opinionated title in the MVP's voice
- "angle": one of ["technical-deep-dive", "practical-tip", "opinion-experience"]
- "topic_tags": array from ["Architecture","Performance","Integration","AI / ML","Forge","ODC","O11","Mobile","DevOps"]
- "platform": array from ["OutSystems Community","LinkedIn","X / Twitter"]
- "summary": string — 2-sentence summary for the Notion notes field
- "outline": array of 5–8 strings — ordered section headings/intent

The 3 posts: one technical deep-dive, one practical tip, one opinion/experience.
Return ONLY the JSON array. Start with [ and end with ].
"""

    raw   = call_claude(prompt, max_tokens=4000)
    plans = _parse_json_response(raw)
    print(f"   ✅ Planned {len(plans)} posts")
    return plans

# ── Agent 2: Writer ─────────────────────────────────────────────────────────

def draft_post_with_placeholders(plan, context):
    """
    Agent 2 — Claude writes the full article and decides WHERE each image should go
    and EXACTLY what that image must show. Produces image_placeholder nodes that
    describe the required visual based on what was just written — not decided in advance.
    """
    outline_str = "\n".join(f"  {i}. {s}" for i, s in enumerate(plan.get("outline", [])))

    prompt = f"""
{VOICE_GUIDE}

Write the full blog post for this plan. Return ONLY a JSON object — no markdown, no explanation.

PLAN:
Title: {plan["title"]}
Angle: {plan.get("angle", "")}
Topics: {", ".join(plan.get("topic_tags", []))}
Summary: {plan.get("summary", "")}

OUTLINE (follow this structure):
{outline_str}

CONTEXT (this week's OutSystems news — for factual grounding):
{context[:3000]}

WRITING RULES:
1. 1400–2000 words. Sub-sections, concrete examples, at least one real code or config snippet.
2. First person. Direct. No marketing fluff — William's voice.
3. For code/config examples use a "code" section (NOT inside paragraph text).
4. IMAGE DENSITY — this is critical: William uses ~1 image every 150-200 words.
   A 1600-word article should have 7-9 image_placeholder nodes.
   EVERY paragraph that describes a specific OutSystems UI screen, action, config panel,
   or tool feature MUST be followed immediately by an image_placeholder for a screenshot of that exact thing.
   Think: "I just told the reader to look at X in the platform — there is a screenshot of X right here."
5. Paragraphs max 1500 chars. Split at sentence boundaries. NEVER put newlines inside paragraph content strings.
6. End with a genuine community question + "Cheers!!! :)"

For image_placeholder nodes — write a precise visual brief, like telling a photographer exactly what to shoot:
- "ODC Studio Logic tab showing the [specific server action] flow with [specific node highlighted]"
- "Service Center Site Properties tab listing environment-specific URL configurations"
- "Service Studio module tree with a dedicated Settings module selected"
- "Architecture diagram showing [the exact data flow described in the paragraph above]"

search_queries: 4 targeted strings for Google/Bing image search — VARY the phrasing:
  1. Most specific: "OutSystems ODC Studio Data Fabric connector configuration screenshot"
  2. Source-specific: "OutSystems ODC Data Fabric medium.com blog screenshot"
  3. Broader same topic: "OutSystems Data Fabric external database connection"
  4. Community: "OutSystems community ODC Data Fabric screenshot"
  NEVER use generic queries like "OutSystems platform" — always include the specific feature name.

Return this JSON:
{{
  "title": "...",
  "topic_tags": [...],
  "platform": [...],
  "summary": "...",
  "sections": [
    {{"type": "heading", "content": "..."}},
    {{"type": "paragraph", "content": "Plain text only — no code, no newlines inside this string"}},
    {{"type": "code", "language": "javascript", "content": "// code here, use \\n for line breaks"}},
    {{
      "type": "image_placeholder",
      "description": "Very specific visual brief — what exactly this image must show",
      "search_queries": ["specific query 1", "specific query 2", "specific query 3"],
      "caption": "Proposed caption"
    }},
    ...
  ]
}}
"""
    raw  = call_claude(prompt)
    return _parse_json_response(raw)

# ── Agent 3: Image Validator (vision) ───────────────────────────────────────

def _verify_image_relevance(image_url, adjacent_text, description):
    """
    Single-image vision check — used by the reader/fixer agents.
    Returns {"ok": bool, "reason": str, "better_query": str|None}
    """
    prompt = f"""You are reviewing a single image to place in a technical OutSystems blog post.

THE SURROUNDING ARTICLE TEXT:
{adjacent_text[:700]}

INTENDED VISUAL: {description}

ACCEPT: Real product UI (correct tool), architecture diagrams that match the concept, relevant blog screenshots.
REJECT: Wrong tool (e.g. Service Studio when text is about ODC Studio), marketing banners, stock photos, unrelated content.

Respond with JSON only:
{{"ok": true_or_false, "reason": "one sentence", "better_query": "improved search query if rejected, else null"}}"""

    resp = call_claude_vision(image_url, prompt, max_tokens=200)
    if not resp:
        return {"ok": False, "reason": "Could not load image", "better_query": None}
    try:
        return _parse_json_response(resp)
    except Exception:
        ok = "true" in resp.lower() and "false" not in resp.lower()
        return {"ok": ok, "reason": resp[:100], "better_query": None}

def _batch_select_image(candidates, adjacent_text, description):
    """
    Human-like image selection: download multiple candidates and send them ALL
    to Claude Vision in a SINGLE API call — like a person visually scanning
    Google Images results and picking the best one.

    Returns {"url": ..., "caption": ..., "source": ...}
         or {"url": None, "better_query": "..."} if nothing fits
         or None on failure.
    """
    import base64
    loaded = []
    for c in candidates:
        url = c.get("url", "")
        if not url or not _image_url_is_usable(url):
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*,*/*"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read()
                ct   = (resp.headers.get("Content-Type", "") or "").lower()
            if len(data) < 800 or len(data) > 4_000_000:
                continue
            if   "png"  in ct: mt = "image/png"
            elif "webp" in ct: mt = "image/webp"
            elif "gif"  in ct: mt = "image/gif"
            else:              mt = "image/jpeg"
            loaded.append({
                "url": url, "candidate": c,
                "b64": base64.standard_b64encode(data).decode("ascii"),
                "mt":  mt,
            })
        except Exception:
            continue
        if len(loaded) >= 7:
            break

    if not loaded:
        return None

    content = [{"type": "text", "text": f"""You are visually browsing image search results to find the best screenshot/diagram for a technical blog post — exactly as a developer would do on Google Images.

WHAT THIS IMAGE MUST ILLUSTRATE (from the article text surrounding this slot):
{adjacent_text[:700] if adjacent_text else description}

INTENDED VISUAL: {description}

Below are {len(loaded)} candidate images (Image 1 through Image {len(loaded)}).
Scan them as you would scan Google Image search results. Pick the ONE that best directly illustrates the article text above.

ACCEPT: Real product UI screenshot (correct tool), architecture diagram matching the concept, release blog image, documentation screenshot.
REJECT: Wrong tool (Service Studio ≠ ODC Studio), marketing banners, stock photos of people, generic diagrams unrelated to the specific concept, conference promo images.

Respond ONLY with JSON — no explanation outside the JSON:
{{"selected": <1-based index or null if NONE are acceptable>, "reason": "one sentence why you picked it or why none work", "better_query": "a more targeted search query if none work, else null"}}"""}]

    for i, img in enumerate(loaded, 1):
        content.append({"type": "text",  "text": f"--- Image {i} ---"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": img["mt"], "data": img["b64"]}})

    try:
        payload = json.dumps({
            "model": CLAUDE_MODEL,
            "max_tokens": 300,
            "messages": [{"role": "user", "content": content}]
        }).encode("utf-8")
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=payload, method="POST", headers={
            "Content-Type": "application/json",
            "x-api-key":    ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01"
        })
        with urllib.request.urlopen(req, timeout=60) as resp:
            out = json.loads(resp.read())
        text   = (out.get("content", [{}])[0].get("text", "") or "").strip()
        result = _parse_json_response(text)
        idx    = result.get("selected")
        if idx and 1 <= int(idx) <= len(loaded):
            chosen = loaded[int(idx) - 1]
            return {
                "url":     chosen["url"],
                "caption": chosen["candidate"].get("title", description),
                "source":  chosen["candidate"].get("source", "vision-selected"),
            }
        return {"url": None, "better_query": result.get("better_query")}
    except Exception as e:
        print(f"       ⚠️  Batch vision failed: {e}")
        return None

def _gather_candidates(description, search_queries, pool, n_per_source=10):
    """
    Multi-source image candidate gathering:
      1. Pool keyword match
      2. DuckDuckGo (API, fast)
      3. Bing Images (Playwright real browser)
      4. Google Images (Playwright real browser)
    Combines and deduplicates, returns up to ~40 candidates.
    """
    candidates = []
    seen = set()

    def add(c_list):
        for c in c_list:
            u = c.get("url", "")
            if u and u not in seen and _image_url_is_usable(u):
                seen.add(u)
                candidates.append(c)

    # 1. Pool keyword match
    words = {w for w in description.lower().split() if len(w) > 3}
    for c in pool:
        if sum(1 for w in words if w in (c.get("title","") + c.get("context","")).lower()) >= 2:
            add([c])

    # 2. DuckDuckGo + Bing + Google for each search query
    for q in search_queries[:4]:
        add(_duckduckgo_images(q, max_results=n_per_source))
        add(_search_images_bing(q, max_results=n_per_source))

    # 3. Google for the most specific query only (slower, save for first query)
    if search_queries:
        add(_search_images_google(search_queries[0], max_results=n_per_source))

    return candidates

def resolve_images_in_post(post, pool):
    """
    Agent 3 — Human-like image search + visual batch selection.
    For each image_placeholder:
      - Gather candidates from DuckDuckGo, Bing Images, Google Images (all via Playwright)
      - Send a batch of up to 7 candidates to Claude Vision in ONE call
      - Claude scans them like a human browsing search results and picks the best
      - If none fit, retry with Claude's suggested better query
      - If still nothing, remove the slot (no wrong image ever placed)
    """
    sections = post.get("sections", [])
    resolved = []

    for i, section in enumerate(sections):
        if section.get("type") != "image_placeholder":
            resolved.append(section)
            continue

        description    = section.get("description", "")
        search_queries = section.get("search_queries", [])
        caption        = section.get("caption", description)

        # Adjacent text = what this image must illustrate
        prev_paras = [s.get("content","") for s in sections[max(0,i-3):i]   if s.get("type")=="paragraph"]
        next_paras = [s.get("content","") for s in sections[i+1:i+3]          if s.get("type")=="paragraph"]
        adjacent   = (" ".join(prev_paras)[-500:] + "\n" + " ".join(next_paras)[:250]).strip() or description

        print(f"     🔎 Searching: {description[:60]}")

        # Gather candidates from all sources
        candidates = _gather_candidates(description, search_queries, pool)
        print(f"       📋 {len(candidates)} candidates from DDG + Bing + Google")

        # Batch visual selection — one Claude call for up to 7 images
        result = _batch_select_image(candidates, adjacent, description)
        placed = False

        if result and result.get("url"):
            resolved.append({"type": "image", "url": result["url"], "caption": caption})
            print(f"       ✅ Selected: {result.get('source','')[:40]}")
            placed = True
        elif result and result.get("better_query"):
            # Claude said none fit but suggested a better query — one retry
            bq = result["better_query"]
            print(f"       🔄 Retry with better query: {bq[:50]}")
            more = _gather_candidates(bq, [bq], pool, n_per_source=8)
            result2 = _batch_select_image(more, adjacent, description)
            if result2 and result2.get("url"):
                resolved.append({"type": "image", "url": result2["url"], "caption": caption})
                print(f"       ✅ Selected on retry")
                placed = True

        if not placed:
            print(f"       ⚠️  No suitable image found — slot removed")

    post["sections"] = resolved
    return post

# ── Agent 4: Reader/Reviewer ─────────────────────────────────────────────────

def self_review_post(post):
    """
    Agent 4 — Claude reads the article as a critical developer reader.
    For each image, uses vision to check: does it genuinely illustrate the adjacent text?
    Returns list of issues: [{section_idx, url, reason, better_query}]
    """
    sections = post.get("sections", [])
    issues   = []

    for i, section in enumerate(sections):
        if section.get("type") != "image":
            continue
        url     = section.get("url", "")
        caption = section.get("caption", "")

        prev_text = " ".join(s.get("content","") for s in sections[max(0,i-2):i]   if s.get("type")=="paragraph")[-400:]
        next_text = " ".join(s.get("content","") for s in sections[i+1:i+3]         if s.get("type")=="paragraph")[:300:]
        adjacent  = f"{prev_text}\n{next_text}".strip()

        prompt = f"""You are a developer reading a technical OutSystems blog post.

SURROUNDING ARTICLE TEXT:
{adjacent[:700]}

IMAGE CAPTION: "{caption}"

Does this image genuinely help a developer understand the surrounding text?
APPROVE if: correct tool shown, illustrates the specific concept, adds visual context.
FLAG if: wrong tool (Service Studio ≠ ODC Studio), marketing/promo art, completely off-topic.

JSON only:
{{"ok": true_or_false, "reason": "one sentence", "better_query": "specific Google/Bing search query for a better image, or null if ok"}}"""

        resp = call_claude_vision(url, prompt, max_tokens=200)
        if not resp:
            continue
        try:
            result = _parse_json_response(resp)
        except Exception:
            continue

        if not result.get("ok"):
            issues.append({
                "section_idx":  i,
                "url":          url,
                "adjacent":     adjacent,
                "reason":       result.get("reason", ""),
                "better_query": result.get("better_query")
            })

    return issues

# ── Agent 5: Fixer ────────────────────────────────────────────────────────────

def fix_post_images(post, issues, pool):
    """
    Agent 5 — Replaces images that failed the reader review.
    Uses the same batch-vision approach: gather candidates, let Claude pick visually.
    """
    sections = post.get("sections", [])
    for issue in issues:
        idx          = issue["section_idx"]
        better_query = issue.get("better_query")
        adjacent     = issue.get("adjacent", better_query or "OutSystems")

        print(f"     🔧 Fixing image {idx}: {issue.get('reason','')[:60]}")

        if not better_query:
            sections[idx] = {"type": "_removed"}
            continue

        candidates = _gather_candidates(better_query, [better_query], pool, n_per_source=8)
        result = _batch_select_image(candidates, adjacent, better_query)

        if result and result.get("url"):
            sections[idx] = {"type": "image", "url": result["url"], "caption": result.get("caption", better_query)}
            print(f"       ✅ Replaced: {result['url'][:60]}")
        else:
            print(f"       ⚠️  No replacement found — removing slot")
            sections[idx] = {"type": "_removed"}

    post["sections"] = [s for s in sections if s.get("type") != "_removed"]
    return post

# ── Full pipeline orchestrator ────────────────────────────────────────────────

MAX_REVIEW_ROUNDS = 2

def draft_and_resolve_posts(plans, context, pool):
    """
    Full per-post pipeline:
      Agent 2: Write article with image_placeholder nodes
      Agent 3: For each placeholder, find + visually validate images against adjacent text
      Agent 4: Self-review — read article as a developer, flag image-text mismatches
      Agent 5: Fix flagged images (validated replacement or remove)
      Repeat review+fix up to MAX_REVIEW_ROUNDS times.
    """
    posts = []
    for i, plan in enumerate(plans, 1):
        title = plan.get("title", "")
        print(f"\n   📝 Post {i}: {title[:60]}")

        # Agent 2: Write
        print(f"      ✍️  Agent 2 (Writer): drafting article...")
        try:
            post = draft_post_with_placeholders(plan, context)
        except Exception as e:
            print(f"      ❌ Draft failed: {e}")
            continue

        # Agent 3: Resolve + validate images against actual paragraphs
        print(f"      👁  Agent 3 (Validator): finding + validating images...")
        post = resolve_images_in_post(post, pool)

        sections   = post.get("sections", [])
        word_count = sum(len(s.get("content","").split()) for s in sections if s.get("type")=="paragraph")
        img_count  = sum(1 for s in sections if s.get("type")=="image")
        print(f"      📊 ~{word_count} words, {img_count} validated image(s)")

        # Agent 4 + 5: Self-review loop
        for round_num in range(1, MAX_REVIEW_ROUNDS + 1):
            print(f"      🔍 Agent 4 (Reader review) — round {round_num}...")
            issues = self_review_post(post)
            if not issues:
                print(f"         ✅ All images approved by reader agent")
                break
            print(f"         ⚠️  {len(issues)} issue(s) — Agent 5 (Fixer) replacing...")
            post = fix_post_images(post, issues, pool)

        img_count = sum(1 for s in post.get("sections",[]) if s.get("type")=="image")
        print(f"      ✅ Final: {img_count} image(s) approved")
        posts.append(post)

    return posts

# ─────────────────────────────────────────────
# STEP 5: Build Notion blocks + push
# ─────────────────────────────────────────────

def chunk_text(text, max_len=1800):
    """Split long text at sentence boundaries to stay under Notion's 2000-char limit."""
    chunks = []
    while len(text) > max_len:
        cut = text.rfind(". ", 0, max_len)
        if cut == -1:
            cut = text.rfind(" ", 0, max_len)
        if cut == -1:
            cut = max_len
        else:
            cut += 1
        chunks.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        chunks.append(text)
    return chunks

def build_notion_blocks(sections):
    """
    Convert pre-resolved sections into Notion API blocks.
    Images are already embedded as {"type":"image","url":"...","caption":"..."} by Claude.
    """
    blocks      = []
    img_count   = 0
    for section in sections:
        stype   = section.get("type", "paragraph")
        content = section.get("content", "")

        if stype == "heading":
            blocks.append({
                "object": "block",
                "type":   "heading_2",
                "heading_2": {
                    "rich_text": [{"type": "text", "text": {"content": (content or "")[:2000]}}]
                }
            })

        elif stype == "paragraph":
            for chunk in chunk_text(content or ""):
                blocks.append({
                    "object": "block",
                    "type":   "paragraph",
                    "paragraph": {
                        "rich_text": [{"type": "text", "text": {"content": chunk}}]
                    }
                })

        elif stype == "code":
            lang = section.get("language", "plain text").lower()
            # Notion supports specific language names; fall back to plain text
            valid_langs = {"javascript","typescript","python","java","c","c++","c#","html","css","sql","bash","json","yaml","go","rust","kotlin","swift"}
            if lang not in valid_langs:
                lang = "plain text"
            for chunk in chunk_text(content or ""):
                blocks.append({
                    "object": "block",
                    "type":   "code",
                    "code": {
                        "rich_text": [{"type": "text", "text": {"content": chunk}}],
                        "language": lang
                    }
                })

        elif stype == "image":
            url     = section.get("url", "")
            caption = section.get("caption", "")
            if url and _image_url_is_usable(url):
                blocks.append(_image_block(url, caption))
                img_count += 1
                print(f"     🖼️  Image: {caption[:60]}")
            elif url:
                print(f"     ⚠️  Skipped unusable image URL: {url[:70]}")

    if img_count == 0:
        print("     ⚠️  No images placed in this post")

    return blocks

def verify_and_fix_notion_images(notion_page_url, post):
    """
    Use Playwright to open the Notion page and check if images loaded.
    For each broken image, find a replacement via DuckDuckGo and patch the Notion block.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("     ⚠️  Playwright not available — skipping image verification")
        return

    # Extract page_id from URL: https://www.notion.so/Title-{id} or notion.so/{id}
    page_id_m = re.search(r"-([a-f0-9]{32})$|notion\.so/([a-f0-9]{32})$", notion_page_url)
    if not page_id_m:
        return
    raw_id = page_id_m.group(1) or page_id_m.group(2)
    page_id = f"{raw_id[:8]}-{raw_id[8:12]}-{raw_id[12:16]}-{raw_id[16:20]}-{raw_id[20:]}"

    print("     🔍 Playwright checking images in Notion...")
    broken_block_ids = []
    broken_contexts = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(notion_page_url, wait_until="domcontentloaded", timeout=45000)
            # Wait for images to attempt loading
            page.wait_for_timeout(3000)
            # Check all img tags: naturalWidth == 0 means broken
            broken = page.evaluate("""() => {
                const imgs = document.querySelectorAll('img');
                return Array.from(imgs).filter(i => i.complete && i.naturalWidth === 0 && i.src.startsWith('http'))
                             .map(i => i.src);
            }""")
            browser.close()
            if broken:
                print(f"     ⚠️  {len(broken)} broken image(s) detected")
            else:
                print("     ✅ All images loaded correctly")
                return
    except Exception as e:
        print(f"     ⚠️  Playwright verification failed: {e}")
        return

    if not broken:
        return

    # Find image blocks in Notion and replace broken ones
    try:
        blocks_resp = notion_request("GET", f"/blocks/{page_id}/children?page_size=100")
        blocks = blocks_resp.get("results", [])
    except Exception as e:
        print(f"     ⚠️  Could not list blocks: {e}")
        return

    broken_set = set(broken)
    for block in blocks:
        if block.get("type") != "image":
            continue
        img_data = block.get("image", {})
        block_url = (img_data.get("external") or {}).get("url", "") or (img_data.get("file") or {}).get("url", "")
        if not block_url:
            continue
        # Check if this block's image URL was broken (match by domain/path prefix)
        is_broken = any(
            block_url.startswith(b.split("?")[0]) or b.startswith(block_url.split("?")[0])
            for b in broken_set
        ) or not _image_url_is_usable(block_url)
        if not is_broken:
            continue

        # Find a replacement
        block_id = block["id"]
        query = post.get("title", "OutSystems platform")
        replacement = None
        for q in [query, f"OutSystems ODC {' '.join(post.get('topic_tags', []))[:40]}"]:
            imgs = _duckduckgo_images(q, max_results=10)
            for c in imgs:
                u = c.get("url", "")
                if _image_url_is_usable(u):
                    replacement = c
                    break
            if replacement:
                break

        if replacement:
            try:
                notion_request("PATCH", f"/blocks/{block_id}", {
                    "image": {
                        "type": "external",
                        "external": {"url": replacement["url"]},
                        "caption": [{"type": "text", "text": {"content": replacement.get("title", "")[:2000]}}]
                    }
                })
                print(f"     🔄 Replaced broken image → {replacement.get('title', '')[:50]}")
            except Exception as e:
                print(f"     ⚠️  Could not patch block {block_id}: {e}")
        else:
            print(f"     ⚠️  No replacement found for broken image in: {post.get('title', '')[:40]}")

def notion_request(method, endpoint, payload=None):
    url  = f"https://api.notion.com/v1{endpoint}"
    data = json.dumps(payload).encode("utf-8") if payload else None
    req  = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization":  f"Bearer {NOTION_TOKEN}",
        "Content-Type":   "application/json",
        "Notion-Version": "2022-06-28"
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise Exception(f"HTTP {e.code} — {body[:500]}")

def _notion_prop_text(page, name):
    """
    Extrai texto plano de uma propriedade de página do Notion,
    lidando com os tipos mais comuns usados no pipeline Meon.
    """
    props = page.get("properties", {})
    p = props.get(name, {})
    ptype = p.get("type")

    if ptype == "title":
        return " ".join(t.get("plain_text", "") for t in p.get("title", []))
    if ptype == "rich_text":
        return " ".join(t.get("plain_text", "") for t in p.get("rich_text", []))
    if ptype == "select":
        sel = p.get("select")
        return (sel or {}).get("name", "") if sel else ""
    if ptype == "date":
        d = p.get("date") or {}
        return d.get("start") or ""
    if ptype == "url":
        return (p.get("url") or "").strip()
    return ""


def _notion_prop_multiselect(page, name):
    """Extrai lista de nomes de uma propriedade multi_select do Notion."""
    props = page.get("properties", {})
    p = props.get(name, {})
    if p.get("type") != "multi_select":
        return []
    opts = p.get("multi_select") or []
    return [o.get("name", "") for o in opts if o.get("name")]


def _notion_prop_first(props, *names):
    """Retorna o primeiro valor não vazio de uma lista de propriedades."""
    for name in names:
        p = props.get(name, {})
        ptype = p.get("type")
        if ptype == "title":
            v = " ".join(t.get("plain_text", "") for t in p.get("title", []))
        elif ptype == "rich_text":
            v = " ".join(t.get("plain_text", "") for t in p.get("rich_text", []))
        elif ptype == "select":
            sel = p.get("select")
            v = (sel or {}).get("name", "") if sel else ""
        elif ptype == "url":
            v = (p.get("url") or "").strip()
        elif ptype == "multi_select":
            opts = p.get("multi_select") or []
            v = [o.get("name", "") for o in opts if o.get("name")]
            v = ", ".join(v) if isinstance(v, list) else str(v)
        else:
            v = ""
        if v and str(v).strip():
            return str(v).strip()
    return ""


def _extract_instagram_handle(raw):
    """
    Extrai handle do Instagram de URL ou texto (@user, instagram.com/user, etc).
    Retorna string vazia se não conseguir extrair.
    """
    if not raw or not isinstance(raw, str):
        return ""
    raw = raw.strip()
    # @username
    m = re.search(r"@([a-zA-Z0-9_.]+)", raw)
    if m:
        return m.group(1).lower()
    # instagram.com/username ou instagram.com/username/
    m = re.search(r"instagram\.com/([a-zA-Z0-9_.]+)", raw, re.I)
    if m:
        handle = m.group(1).lower()
        if handle in ("p", "reel", "reels", "stories", "explore", "direct"):
            return ""
        return handle
    # só o handle mesmo (sem @)
    if raw and len(raw) < 50 and re.match(r"^[a-zA-Z0-9_.]+$", raw):
        return raw.lower()
    return ""


def load_meon_clients_from_notion():
    """
    Carrega clientes do banco Meon – Clientes no Notion.
    Retorna lista de dicts no formato: nome, website, descricao, tom_voz, plataformas, instagram_handle.
    Filtra por Status = Ativo quando a propriedade existir; caso contrário retorna todos.
    """
    if not MEON_CLIENTS_DATABASE_ID:
        return []

    pages = []
    payload = {"page_size": 100}
    cursor = None

    while True:
        if cursor:
            payload["start_cursor"] = cursor
        try:
            resp = notion_request("POST", f"/databases/{MEON_CLIENTS_DATABASE_ID}/query", payload)
        except Exception as e:
            print(f"⚠️  Não foi possível carregar clientes do Notion: {e}")
            return []

        results = resp.get("results", [])
        if not results:
            break
        pages.extend(results)
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
        if not cursor:
            break

    clients = []
    for pg in pages:
        props = pg.get("properties", {})

        # Nome — título ou primeira prop title
        nome = _notion_prop_first(props, "Nome", "Name", "nome")
        if not nome:
            continue

        # Status — pular inativos quando a propriedade existir
        status = _notion_prop_first(props, "Status", "status")
        inactive = ("inativo", "pausado", "arquivado", "cancelado", "pausa", "desativado", "inactive", "paused")
        if status and status.lower().strip() in inactive:
            continue

        # Propriedades flexíveis (tenta nomes em pt e en)
        website = _notion_prop_first(props, "Website", "Site", "website", "URL")
        instagram_raw = _notion_prop_first(props, "Instagram", "instagram")
        competidores_raw = _notion_prop_first(props, "Competidores Instagram", "competidores_instagram")
        referencias_raw = _notion_prop_first(props, "Referências Internacionais", "Referências Instagram", "instagram_referencias")
        tom_voz = _notion_prop_first(props, "Tom de Voz", "Tom de voz", "tom_voz", "Voice")
        produtos = _notion_prop_first(props, "Produtos/Serviços", "Produtos", "Descrição", "descricao", "Description")
        publico = _notion_prop_first(props, "Público-Alvo", "Público", "publico_alvo")
        notas = _notion_prop_first(props, "Notas", "notas", "Notes")

        descricao_parts = [p for p in [produtos, publico, notas] if p]
        descricao = " ".join(descricao_parts) if descricao_parts else (produtos or f"Marca {nome}")

        # Plataformas — multi_select ou select
        plataformas = _notion_prop_multiselect(pg, "Plataformas Ativas")
        if not plataformas:
            plataformas = _notion_prop_multiselect(pg, "Plataformas")
        if not plataformas:
            p_str = _notion_prop_first(props, "Plataforma", "Plataformas Ativas")
            if p_str:
                plataformas = [x.strip() for x in p_str.replace(",", " ").split() if x.strip()]
        if not plataformas:
            plataformas = ["Instagram"]

        instagram_handle = _extract_instagram_handle(instagram_raw)

        skip = {"p", "reel", "reels", "explore", "stories", "direct"}
        instagram_competitors = []
        if competidores_raw:
            for part in re.split(r"[,;]\s*|\n", competidores_raw):
                h = (_extract_instagram_handle(part.strip()) or part.strip().strip("@").lower()).strip()
                if h and len(h) < 35 and h not in skip:
                    instagram_competitors.append(h)

        # Referências internacionais (marcas fora do Brasil para inspiração visual)
        instagram_references = []
        if referencias_raw:
            for part in re.split(r"[,;]\s*|\n", referencias_raw):
                h = (_extract_instagram_handle(part.strip()) or part.strip().strip("@").lower()).strip()
                if h and len(h) < 35 and h not in skip:
                    instagram_references.append(h)

        clients.append({
            "nome": nome,
            "website": website or "",
            "descricao": descricao[:500],
            "tom_voz": tom_voz or "",
            "plataformas": plataformas,
            "instagram_handle": instagram_handle,
            "instagram_competitors": instagram_competitors,
            "instagram_references": instagram_references,
        })

    return clients


def load_meon_history_from_notion(max_pages=200):
    """
    Carrega o máximo possível de histórico do banco Meon – Pipeline de Conteúdo,
    para dar contexto ao planner e evitar repetição de temas/ângulos.
    Retorna um texto em pt-BR agrupado por cliente.
    """
    pages = []
    payload = {
        "page_size": 100,
        "sorts": [
            {"property": "Data Publicação", "direction": "descending"}
        ],
    }
    cursor = None

    while len(pages) < max_pages:
        if cursor:
            payload["start_cursor"] = cursor
        try:
            resp = notion_request("POST", f"/databases/{MEON_PIPELINE_DATABASE_ID}/query", payload)
        except Exception as e:
            print(f"⚠️  Não foi possível carregar histórico do Notion: {e}")
            break

        results = resp.get("results", [])
        if not results:
            break
        pages.extend(results)

        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
        if not cursor:
            break

    if not pages:
        return ""

    por_cliente = {}
    for pg in pages[:max_pages]:
        cliente = _notion_prop_text(pg, "Cliente") or "Desconhecido"
        titulo = _notion_prop_text(pg, "Título") or "Sem título"
        plataforma = _notion_prop_text(pg, "Plataforma") or "Desconhecida"
        data_pub = _notion_prop_text(pg, "Data Publicação") or "sem data"
        status = _notion_prop_text(pg, "Status") or ""

        linha = f"- {data_pub} | {plataforma} | {titulo}"
        if status:
            linha += f" (status: {status})"

        por_cliente.setdefault(cliente, []).append(linha)

    linhas = []
    for cliente, itens in sorted(por_cliente.items()):
        linhas.append(f"{cliente}:")
        # Limita para não explodir o prompt, mas ainda assim captura um bom histórico
        for item in itens[:80]:
            linhas.append(f"  {item}")
        linhas.append("")

    return "\n".join(linhas).strip()

def push_to_notion(post):
    """
    Novo push para o pipeline social da Meon.

    Espera um dicionário `post` já em formato de social media, por exemplo:
    {
        "cliente": "Nó & Nó",
        "plataforma": "Instagram",
        "titulo": "Título do post",
        "copy": "Legenda completa em pt-BR...",
        "brief_visual": "Instruções claras para o designer...",
        "hashtags": "#tag1 #tag2",
        "urls_imagens": "",
        "validador": "Agente Meon",
        "data_publicacao": "2026-03-12",  # opcional; se ausente cai para hoje (UTC)
        "status": "Planejado",
    }
    """
    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    data_publicacao = post.get("data_publicacao") or today_iso
    status = post.get("status") or "Planejado"

    def _rt(text):
        if not text:
            return []
        return [{"type": "text", "text": {"content": str(text)[:2000]}}]

    # Constrói blocos filhos: moodboard primeiro (como designer faria) → opções legenda → brief visual
    children = []

    # 1. Referências Visuais / Moodboard — no topo para o designer ver primeiro
    urls_str = post.get("urls_imagens") or ""
    if urls_str:
        children.append({
            "object": "block",
            "type": "heading_2",
            "heading_2": {"rich_text": [{"type": "text", "text": {"content": "📎 Referências Visuais / Moodboard"}}]},
        })
        for m in re.findall(r"https?://\S+", urls_str):
            url = m.strip().rstrip(".,);]")
            caption = (post.get("titulo") or post.get("cliente") or "")[:80]
            if _image_url_is_usable(url):
                children.append(_image_block(url, caption))
            else:
                children.append({
                    "object": "block",
                    "type": "bookmark",
                    "bookmark": {
                        "url": url,
                        "caption": [{"type": "text", "text": {"content": caption}}]
                    }
                })

    # 2. Opções de Legenda (Narrativa, Estratégica, Empática) — quando disponíveis
    copy_opcoes = (post.get("copy_opcoes") or "").strip()
    if copy_opcoes:
        children.append({
            "object": "block",
            "type": "heading_2",
            "heading_2": {"rich_text": [{"type": "text", "text": {"content": "Opções de Legenda"}}]},
        })
        for raw_line in copy_opcoes.splitlines():
            line = raw_line.rstrip()
            if not line:
                continue
            children.append({
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"type": "text", "text": {"content": line[:2000]}}]},
            })

    brief = (post.get("brief_visual") or "").strip()
    if brief:
        # Heading "Brief Visual"
        children.append({
            "object": "block",
            "type": "heading_2",
            "heading_2": {
                "rich_text": [{"type": "text", "text": {"content": "Brief Visual"}}]
            },
        })
        # Cada linha do briefing vira um bloco — simulando um doc rápido de layout.
        for raw_line in brief.splitlines():
            line = raw_line.rstrip()
            if not line:
                continue
            # Linhas que começam com "-" viram bullet lists, o resto parágrafo.
            if line.lstrip().startswith("-"):
                content = line.lstrip()[1:].strip() or "-"
                children.append({
                    "object": "block",
                    "type": "bulleted_list_item",
                    "bulleted_list_item": {
                        "rich_text": [{"type": "text", "text": {"content": content[:2000]}}],
                    },
                })
            else:
                children.append({
                    "object": "block",
                    "type": "paragraph",
                    "paragraph": {
                        "rich_text": [{"type": "text", "text": {"content": line[:2000]}}],
                    },
                })

    payload = {
        "parent": {"database_id": MEON_PIPELINE_DATABASE_ID},
        "properties": {
            "Título":      {"title": _rt(post.get("titulo") or post.get("title") or "Post sem título")},
            "Cliente":     {"rich_text": _rt(post.get("cliente", ""))},
            "Plataforma":  {"select": {"name": post.get("plataforma", "Instagram")}},
            "Status":      {"select": {"name": status}},
            "Copy":        {"rich_text": _rt(post.get("copy", ""))},
            "Brief Visual":{"rich_text": _rt(post.get("brief_visual", ""))},
            "Hashtags":    {"rich_text": _rt(post.get("hashtags", ""))},
            "URLs Imagens":{"rich_text": _rt(post.get("urls_imagens", ""))},
            "Validador":   {"rich_text": _rt(post.get("validador", "Agente Meon Social"))},
            "Data Publicação": {
                "date": {"start": data_publicacao}
            },
        },
    }

    if children:
        payload["children"] = children

    result = notion_request("POST", "/pages", payload)
    return result.get("url", "")

# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────

def main():
    """
    Nova função principal: Agência Meon de Social Media.

    Em vez de gerar posts de blog sobre OutSystems, este fluxo:
    - Gera ideias de posts diários para cada cliente configurado em MEON_CLIENTS_META
    - Gera a copy completa, briefing visual e hashtags em pt-BR
    - Cria cards no banco "Meon - Pipeline de Conteúdo" no Notion
    """
    print("\n🚀 Meon – Agente de Social Media")
    print(f"   {datetime.now().strftime('%Y-%m-%d %H:%M')}\n")

    hoje = datetime.now().strftime("%Y-%m-%d")

    if not GEMINI_API_KEY and not GROQ_API_KEY and not ANTHROPIC_API_KEY:
        print("❌ ERRO: configure GEMINI_API_KEY, GROQ_API_KEY ou ANTHROPIC_API_KEY no .env.")
        return
    if "YOUR_" in NOTION_TOKEN or not NOTION_TOKEN:
        print("❌ ERRO: configure NOTION_TOKEN no .env.")
        return
    if not MEON_PIPELINE_DATABASE_ID:
        print("❌ ERRO: configure MEON_PIPELINE_DATABASE_ID no .env.")
        return
    if not MEON_CLIENTS_DATABASE_ID:
        print("❌ ERRO: configure MEON_CLIENTS_DATABASE_ID no .env.")
        return

    if not APIFY_TOKEN:
        print("⚠️  APIFY_TOKEN não configurado — Instagram via Instaloader/Pixwox pode falhar (401/bloqueios).")
        print("   Para scraping confiável: apify.com → crie conta → API token → APIFY_TOKEN no .env")

    # Carrega clientes dinamicamente do Notion (Meon - Clientes)
    print("📋 Carregando clientes do Notion (Meon - Clientes)...")
    clients = load_meon_clients_from_notion()
    if not clients:
        print("❌ Nenhum cliente ativo encontrado no banco Meon - Clientes. Verifique o banco e o filtro Status.")
        return
    print(f"   ✅ {len(clients)} cliente(s) carregado(s): {', '.join(c['nome'] for c in clients)}")

    # Descoberta automática: competidores Brasil + referências internacionais (quando vazios)
    if DISCOVER_INSTAGRAM_BRANDS:
        for c in clients:
            need_comp = not (c.get("instagram_competitors"))
            need_ref = not (c.get("instagram_references"))
            if need_comp or need_ref:
                print(f"\n🔎 Descobrindo perfis para {c['nome']} (LLM + hashtags)...")
                try:
                    disc = _discover_instagram_brands(c, use_llm=True, use_hashtags=True)
                    if need_comp and disc.get("competitors"):
                        c["instagram_competitors"] = disc["competitors"]
                        print(f"   ✅ Competidores Brasil: {', '.join('@' + h for h in disc['competitors'][:4])}")
                    if need_ref and disc.get("references"):
                        c["instagram_references"] = disc["references"]
                        print(f"   ✅ Referências internacionais: {', '.join('@' + h for h in disc['references'][:4])}")
                except Exception as e:
                    print(f"   ⚠️  Descoberta falhou: {e}")

    # Etapa 0 – Pesquisa: captura voz e estilo do social media real de cada cliente
    print("\n🔍 Pesquisando feed e voz de cada cliente no Instagram...")
    brands_context = []
    for c in clients:
        research = _fetch_client_social_research(c, max_captions=10)
        if research:
            print(f"   ✅ {c['nome']}: legendas do @{(c.get('instagram_handle') or '').strip()} analisadas")
        block = (
            f"- {c['nome']} ({', '.join(c['plataformas'])}) | site: {c['website']}\n"
            f"  Descrição: {c['descricao']}\n"
            f"  Tom de voz: {c['tom_voz']}\n"
        )
        if research:
            block += research
        brands_context.append(block)
    brands_text = "\n".join(brands_context)

    # Histórico: antes de gerar novas ideias, preenche o máximo possível
    # de histórico de posts já existentes no Notion, para evitar repetição.
    history_text = load_meon_history_from_notion(max_pages=200)

    # Posts per client — index matches client order loaded from Notion
    POSTS_PER_CLIENT_LIST = [2, 3]   # client 1: 2 posts, client 2: 3 posts
    ALL_PILLARS = ["dor", "objeção", "desejo", "trend", "meme_engajamento"]
    ALL_FUNNELS = ["topo", "meio", "fundo"]

    def _plan_one_post(client_block, client_name, hist, planned_titles, used_pillars, used_funnels):
        """Plans exactly 1 post for a client, steering away from already-used pillars/funnels."""
        remaining_pillars = [p for p in ALL_PILLARS if p not in used_pillars] or ALL_PILLARS
        remaining_funnels = [f for f in ALL_FUNNELS if f not in used_funnels] or ALL_FUNNELS
        avoid_block = (
            "\n".join(f"- {t}" for t in planned_titles)
            if planned_titles else "(nenhum ainda)"
        )
        prompt = f"""Você é uma social media sênior especializada no segmento materno-infantil.

MARCA: {client_name}
CONTEXTO:
{client_block}

HISTÓRICO RECENTE NO NOTION (não repita estes temas):
{hist if hist else '[Sem histórico ainda.]'}

POSTS JÁ PLANEJADOS NESTA SESSÃO (não repita):
{avoid_block}

Hoje é {hoje}.

⚠️ OBRIGATÓRIO:
- Retorne EXATAMENTE 1 objeto JSON (não um array, não texto extra).
- Use pilar: {remaining_pillars[0]} (evite: {', '.join(used_pillars) if used_pillars else 'nenhum'}).
- Use etapa de funil: {remaining_funnels[0]} (evite: {', '.join(used_funnels) if used_funnels else 'nenhum'}).
- Plataforma: Instagram ou TikTok.
- Ângulo não óbvio — proibido "5 dicas...", "você sabia...".
- Responda SOMENTE em pt-BR com o JSON abaixo. Zero texto fora do JSON.

{{"cliente": "{client_name}", "plataforma": "Instagram", "tipo": "feed", "objetivo": "awareness", "etapa_funil": "{remaining_funnels[0]}", "pilar_editorial": "{remaining_pillars[0]}", "titulo": "...", "angulo": "..."}}"""
        for attempt in range(2):
            try:
                raw = call_claude(prompt, max_tokens=600)
                data = _parse_json_response(raw)
                if isinstance(data, list) and data:
                    data = data[0]
                if isinstance(data, dict) and data.get("titulo"):
                    data["cliente"] = client_name
                    return data
            except Exception as e:
                if attempt == 0:
                    continue
                print(f"   ⚠️ Planner falhou para {client_name}: {e}")
        return None

    # ── Pipeline: um post de ponta a ponta antes de começar o próximo ──────────
    posts_final = []
    # Tracks fingerprints AND raw URLs of images already used this run.
    # Using fingerprints ensures Instagram CDN variants (different auth tokens /
    # edge nodes) are correctly recognised as the same photo.
    global_seen_image_urls: set = set()   # raw URLs (for backward compat)
    global_seen_fps: set = set()          # fingerprints (CDN-agnostic dedup)

    # Build per-client counts — fallback to last value if list is shorter than clients
    posts_per_client = [
        POSTS_PER_CLIENT_LIST[i] if i < len(POSTS_PER_CLIENT_LIST) else POSTS_PER_CLIENT_LIST[-1]
        for i in range(len(clients))
    ]
    total_posts = sum(posts_per_client)
    post_counter = 0

    for ci, (c, block) in enumerate(zip(clients, brands_context)):
        n_posts = posts_per_client[ci]
        planned_titles: list = []
        used_pillars:   list = []
        used_funnels:   list = []

        for j in range(n_posts):
            post_counter += 1
            sep = "─" * 60
            print(f"\n{sep}")
            print(f"📝 Post {post_counter}/{total_posts} — {c['nome']} ({j+1}/{n_posts})")
            print(sep)

            plano = _plan_one_post(block, c["nome"], history_text,
                                   planned_titles, used_pillars, used_funnels)
            if not plano:
                print(f"   ❌ Falha ao planejar — pulando.")
                continue

            planned_titles.append(plano.get("titulo", ""))
            used_pillars.append(plano.get("pilar_editorial", ""))
            used_funnels.append(plano.get("etapa_funil", ""))

            # ── Writer ──────────────────────────────────────────────────────
            cliente      = plano.get("cliente", c["nome"])
            plataforma   = plano.get("plataforma", "Instagram")
            tipo         = plano.get("tipo", "feed")
            objetivo     = plano.get("objetivo", "awareness")
            etapa_funil  = plano.get("etapa_funil", "meio")
            pilar_editorial = plano.get("pilar_editorial", "desejo")
            titulo       = plano.get("titulo") or f"Post {post_counter}"
            angulo       = plano.get("angulo", "")

            # meta is guaranteed since we're iterating clients directly
            meta = c

            # ── Writer ──────────────────────────────────────────────────────────
            spec = MEON_SPECS.get(tipo.lower(), MEON_SPECS.get("feed", {}))
            spec_text = ""
            if spec:
                spec_text = f"""
ESPECIFICAÇÕES DO FORMATO ({spec.get('nome', tipo)}):
- Formato: {spec.get('formato', 'N/A')}
- Duração: {spec.get('duracao', 'N/A')}
- Regras: {chr(10).join('- ' + s for s in spec.get('specs', []))}
"""
            client_research = _fetch_client_social_research(meta, max_captions=8)
            research_block = f"\nPESQUISA DO FEED REAL DA MARCA (legendas reais do Instagram — replique este estilo):\n{client_research}\n" if client_research else ""

            writer_prompt = f"""
{MEON_AGENCY_GUIDANCE}

MARCA:
- Nome: {meta['nome']}
- Site: {meta['website']}
- Descrição: {meta['descricao']}
- Tom de voz: {meta['tom_voz']}
- Plataformas: {', '.join(meta['plataformas'])}
{research_block}

PLANO DE POST:
- Plataforma: {plataforma} | Tipo: {tipo} | Objetivo: {objetivo}
- Etapa funil: {etapa_funil} | Pilar: {pilar_editorial}
- Título: {titulo} | Ângulo: {angulo}
{spec_text}

TAREFA:
Entregue SEMPRE as 3 versões de legenda (Narrativa, Estratégica, Empática) e o briefing visual com as 3 CAMADAS OBRIGATÓRIAS:

CAMADA 1 — DIREÇÃO DE ARTE:
1. DIMENSÕES: tamanho exato (ex: 1080x1080 px, 4:5, 9:16) — use o formato do spec acima
2. ESTILO DE FOTOGRAFIA: flat lay, editorial, lifestyle, produto em cena, etc.
3. DISPOSIÇÃO DOS ELEMENTOS: composição, onde ficam produto/texto/negativo, paleta, mood

CAMADA 2 — PERFIS REFERÊNCIA (posts completos e inspiracionais):
4. 2–3 @perfis do Instagram com posts que inspiram este post — mencione o tipo de conteúdo que fazem (ex: "@zara_kids — posts de lifestyle com criança em cena, paleta neutra e luz natural")
   IMPORTANTE: Referencie POSTS COMPLETOS com conteúdo/legenda, não imagens soltas. O designer precisa de inspiração de execução criativa completa.

CAMADA 3 — BRIEFING DESIGNER:
5. Instruções técnicas claras e acionáveis: o que criar, em que ordem, referências de execução

O brief DEVE ser específico. Vago = rejeitado. Inclua sempre: tamanho, estilo fotográfico, perfis com posts reais e disposição dos elementos.

Sugira 4–6 queries de busca de imagem (Pinterest, Google, etc.). Ex: "moda infantil flat lay algodão", "baby fashion soft palette".

Responda APENAS em pt-BR e SOMENTE com um JSON. Use \\n para quebras de linha — nunca newline literal.
{{
  "cliente": "{meta['nome']}",
  "plataforma": "{plataforma}",
  "titulo": "...",
  "copy_narrativa": "...",
  "copy_estrategica": "...",
  "copy_empatica": "...",
  "copy": "...",
  "brief_visual": "CAMADA 1 — DIREÇÃO DE ARTE\\nDIMENSÕES: 1080x1080 px (1:1)\\nESTILO: flat lay / editorial\\nDISPOSIÇÃO: composição, paleta, elementos\\n\\nCAMADA 2 — PERFIS REFERÊNCIA (posts completos e inspiracionais)\\n@perfil1 — descrição do tipo de post que inspira\\n@perfil2 — descrição do tipo de post que inspira\\n\\nCAMADA 3 — BRIEFING DESIGNER\\nInstruções técnicas claras para execução...",
  "queries_imagens": ["query 1 para Pinterest/Google", "query 2", "query 3", "query 4"],
  "hashtags": "#tag1 #tag2 ...",
  "urls_imagens": "",
  "validador": "Agente Meon Social",
  "data_publicacao": "{hoje}",
  "status": "Planejado"
}}
"""

            try:
                raw_post = call_claude(writer_prompt, max_tokens=4000)
                post_json = _parse_json_response(raw_post)
                # LLM sometimes wraps a single object in an array
                if isinstance(post_json, list) and post_json:
                    post_json = post_json[0]
                if not isinstance(post_json, dict):
                    raise ValueError(f"Writer retornou tipo inesperado: {type(post_json)}")
            except Exception as e:
                print(f"   ❌ Falha ao escrever post {post_counter} ({cliente}): {e}")
                continue

            # 3 versões de legenda: Narrativa, Estratégica, Empática (guia da agência)
            c_n = post_json.get("copy_narrativa", "").strip()
            c_e = post_json.get("copy_estrategica", "").strip()
            c_p = post_json.get("copy_empatica", "").strip()
            raw_copy = (post_json.get("copy", "") or "").strip()
            if raw_copy.lower() in {"copy_narrativa", "copy_estrategica", "copy_empatica", "..."}:
                raw_copy = ""
            copy_aprovada = raw_copy or c_n or c_e or c_p
            if _looks_incomplete_text(copy_aprovada):
                candidates_copy = [cx for cx in [c_n, c_e, c_p] if cx and not _looks_incomplete_text(cx)]
                if candidates_copy:
                    copy_aprovada = max(candidates_copy, key=len)
            copy_opcoes = ""
            if c_n or c_e or c_p:
                parts = [f"🟦 NARRATIVA\n{c_n}" if c_n else "", f"🟩 ESTRATÉGICA\n{c_e}" if c_e else "", f"🟧 EMPÁTICA\n{c_p}" if c_p else ""]
                copy_opcoes = "\n\n".join(p for p in parts if p)

            # Normaliza e empurra para o pipeline Meon
            queries_imgs = post_json.get("queries_imagens")
            if isinstance(queries_imgs, list):
                queries_imgs = [str(q).strip() for q in queries_imgs if str(q).strip()][:8]
            else:
                queries_imgs = []

            post_social = {
                "cliente": post_json.get("cliente") or meta["nome"],
                "plataforma": post_json.get("plataforma") or plataforma,
                "titulo": post_json.get("titulo") or titulo,
                "angulo": angulo,
                "copy": copy_aprovada,
                "copy_opcoes": copy_opcoes,
                "brief_visual": post_json.get("brief_visual", ""),
                "queries_imagens": queries_imgs,
                "hashtags": post_json.get("hashtags", ""),
                "urls_imagens": post_json.get("urls_imagens", ""),
                "validador": post_json.get("validador", "Agente Meon Social"),
                "data_publicacao": post_json.get("data_publicacao") or hoje,
                "status": post_json.get("status") or "Planejado",
            }

            # Agente Brief QA
            print(f"   ✓ Brief QA: validando estrutura...")
            ok_qa, issues_qa, post_social = _brief_qa_agent(meta, post_social)
            if not ok_qa:
                print(f"      ⚠️ Brief incompleto: {issues_qa[:2]}. Continuando com ressalvas.")

            # Agente Copy Editor
            print(f"   ✓ Copy Editor: revisando legenda...")
            post_social = _copy_editor_agent(meta, post_social)

            # Agente Consistência
            ok_cons, warn_cons = _consistency_agent(post_social, history_text, cliente)
            if warn_cons:
                print(f"      ⚠️ Consistência: {warn_cons}")

            # Agente Trend/Sensitivity
            safe_sens, issues_sens = _trend_sensitivity_agent(meta, post_social)
            if not safe_sens and issues_sens:
                print(f"      ⚠️ Sensibilidade: {issues_sens[0]}")
                if "claim" in issues_sens[0].lower():
                    post_social = _soften_unverifiable_claims(meta, post_social, issues_sens[0])

            # Agente Coletor + Validador de imagens
            print(f"   🖼️ Coletando referências visuais (Instagram, Pinterest, DDG, Google, Bing, Unsplash)...")
            post_social = _auto_image_refs_for_social(
                meta, post_social, max_images=8,
                exclude_urls=global_seen_fps   # fingerprint-based dedup
            )
            print(f"   ✓ Validador de Imagens: revisando alinhamento brief ↔ imagens...")
            post_social = _validator_agent_images(meta, post_social)
            n_imgs = len([u for u in (post_social.get("urls_imagens") or "").strip().splitlines() if u.strip()])
            if n_imgs:
                print(f"      ✅ {n_imgs} referência(s) aprovada(s) para moodboard")
            else:
                print(f"      ⚠️ Nenhuma imagem passou na validação")

            # Agente Creative Director — gate final com até 3 ciclos de auto-correção
            print(f"   ✓ Creative Director: aprovação final...")
            MAX_CD_RETRIES = 3
            approve_cd, feedback_cd = _creative_director_agent(meta, post_social)
            for _cd_attempt in range(MAX_CD_RETRIES):
                if approve_cd:
                    break
                print(f"      ⚠️ Ajuste {_cd_attempt + 1}/{MAX_CD_RETRIES} após feedback: {feedback_cd}")
                post_social = _repair_post_social(meta, post_social, feedback_cd)
                post_social = _brief_qa_agent(meta, post_social)[2]
                post_social = _copy_editor_agent(meta, post_social)
                approve_cd, feedback_cd = _creative_director_agent(meta, post_social)
            if not approve_cd:
                print(f"      ❌ Rejeitado após {MAX_CD_RETRIES} tentativas: {feedback_cd}. Post não será enviado ao Notion.")
                continue

            # Register this post's images so subsequent posts don't reuse them.
            # Store both the raw URL and its CDN-agnostic fingerprint.
            for _u in (post_social.get("urls_imagens") or "").strip().splitlines():
                _u = _u.strip()
                if _u:
                    global_seen_image_urls.add(_u)
                    global_seen_fps.add(_image_fingerprint(_u))

            try:
                print(f"   📝 Criando card no Notion: {post_social['cliente']} – {post_social['plataforma']} – {post_social['titulo']}")
                notion_url = push_to_notion(post_social)
                if notion_url:
                    print(f"      ✅ Notion: {notion_url}")
                posts_final.append(post_social)
            except Exception as e:
                print(f"      ❌ Falha ao enviar para Notion: {e}")

    if not posts_final:
        print("\n❌ Nenhum post foi criado no Notion.")
    else:
        print(f"\n✅ {len(posts_final)} posts criados no banco 'Meon - Pipeline de Conteúdo' no Notion.\n")

if __name__ == "__main__":
    main()


























