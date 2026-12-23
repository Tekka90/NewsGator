"""All LLM prompts live here (SPEC §8). Every prompt requests structured JSON.

Language invariant: summaries/headlines are written in `SUMMARY_LANGUAGE` — the
language name is injected into prompts, never hardcoded.
"""

from app.core.config import settings

LANGUAGE_NAMES = {
    "en": "English",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "ru": "Russian",
    "zh": "Chinese",
    "ja": "Japanese",
    "ar": "Arabic",
    "ko": "Korean",
    "pl": "Polish",
    "sv": "Swedish",
    "da": "Danish",
    "fi": "Finnish",
    "no": "Norwegian",
}


def summary_language_name(lang_code: str | None = None) -> str:
    code = lang_code or settings.summary_language
    return LANGUAGE_NAMES.get(code, code)


MEDIA_KIND_VIDEO = "video"

# Applied only when the source is a video (media_kind == "video"): the text is an automatic
# spoken transcript, so the summary/headline must not echo the (often clickbait) video title.
VIDEO_GUIDANCE = (
    "The source is an automatic spoken transcript of a video, possibly noisy, in the "
    "speaker's language; it may be preceded by the page's own short description of the "
    "video, or be only that description when no captions exist. Ignore greetings, sponsor "
    "reads, subscribe/like requests and "
    "channel promotion. Write a neutral, factual summary of what is actually said. Do not "
    "reuse or imitate the original video title; no clickbait, no questions."
)
VIDEO_HEADLINE_GUIDANCE = (
    "These summaries come from a video transcript. Write a neutral, factual headline of "
    "what is actually said; do not reuse or imitate the original video title; no clickbait "
    "and no questions."
)


def summarize_article(
    title: str,
    text: str,
    taxonomy: list[str],
    lang_code: str | None = None,
    media_kind: str | None = None,
) -> tuple[str, str]:
    """Per-article summary + category (+ headline when settings.headline_in_summary).
    Returns (system, user).

    The text is sent whole: the caller (process.summarize_article) condenses anything that
    does not fit the model context (services/llm_budget.py) before calling this.
    """
    lang = summary_language_name(lang_code)
    guidance = f"\n{VIDEO_GUIDANCE}\n" if media_kind == MEDIA_KIND_VIDEO else ""
    categories = ", ".join(taxonomy)
    headline_instructions, json_example = _headline_in_summary_parts(lang, media_kind)
    system = (
        f"You are a news summarizer for a personal news reader. Always write in {lang}. "
        "Reply with ONLY a valid JSON object."
    )
    user = f"""Summarize the following news article in {lang} (2-4 sentences, factual, no opinion).
{guidance}
Also assign exactly one category from this list: {categories}

If — and only if — none of the listed categories fit this article well, also
propose a short new category name (2-3 words, in {lang}) in "suggested_category".
Otherwise set "suggested_category" to null. Do not propose a new category just
because a listed one is a loose fit; only when the article is clearly about a
recurring topic none of them cover.
{headline_instructions}
Reply with JSON: {json_example}

Article title: {title}

Article text:
{text}"""
    return system, user


def _headline_in_summary_parts(lang: str, media_kind: str | None) -> tuple[str, str]:
    """(prompt paragraph, JSON example) for the summarize call; headline only when enabled."""
    fields = '"summary": "...", "category": "...", "suggested_category": "... or null"'
    if not settings.headline_in_summary:
        return "", "{" + fields + "}"
    video = (
        " For the headline: neutral and factual, based on what is actually said; do not "
        "reuse or imitate the original video title; no clickbait, no questions."
        if media_kind == MEDIA_KIND_VIDEO
        else ""
    )
    paragraph = (
        f"\nAlso write one short headline ({_headline_words()}) in {lang} capturing the story,\n"
        f"based on the summary you just wrote.{video}\n"
    )
    return paragraph, "{" + fields + ', "headline": "..."}'


def _headline_words() -> str:
    low, high = settings.headline_min_words, settings.headline_max_words
    return f"{low}-{high} words" if low > 0 else f"max {high} words"


def _summary_sentences() -> str:
    return f"{settings.summary_min_sentences}-{settings.summary_max_sentences} sentences"


def condense_chunk(text: str, max_words: int) -> tuple[str, str]:
    """Map step of the long-text map-reduce: extract the facts of one chunk."""
    system = (
        "You extract facts from a part of a longer text for a personal news reader. "
        "Reply with ONLY a valid JSON object."
    )
    user = f"""Extract every fact, name, figure and claim from the text below, keeping their
order. No opinion, no commentary, no introduction. Write in the same language as the text,
in at most {max_words} words.

Reply with JSON: {{"digest": "..."}}

Text:
{text}"""
    return system, user


def story_headline(
    article_summaries: list[str], lang_code: str | None = None, media_kind: str | None = None
) -> tuple[str, str]:
    """Generate a short story headline from member article summaries."""
    lang = summary_language_name(lang_code)
    guidance = f"\n{VIDEO_HEADLINE_GUIDANCE}\n" if media_kind == MEDIA_KIND_VIDEO else ""
    joined = "\n\n".join(f"- {s}" for s in article_summaries[:10])
    system = (
        f"You write short, factual news headlines in {lang}. Reply with ONLY a valid JSON object."
    )
    user = f"""These summaries describe the same news story:

{joined}
{guidance}
Write one short headline ({_headline_words()}) in {lang} capturing the story.

Reply with JSON: {{"headline": "..."}}"""
    return system, user


def novelty_check(story_summary: str, new_article_summary: str) -> tuple[str, str]:
    """Does the new article add facts to the story? (SPEC §5)"""
    system = "You compare news summaries. Reply with ONLY a valid JSON object."
    user = f"""Current story summary:
{story_summary}

New article summary:
{new_article_summary}

Does the new article add any NEW facts or developments not already covered by the
story summary?

Reply with JSON: {{"new_facts": true|false, "added": "short description or empty"}}"""
    return system, user


def merge_story_summary(
    old_summary: str, new_article_summary: str, lang_code: str | None = None
) -> tuple[str, str]:
    """Merge a new article's facts into a story; also refresh the headline."""
    lang = summary_language_name(lang_code)
    system = (
        f"You merge news summaries into a single coherent summary in {lang}. "
        "Reply with ONLY a valid JSON object."
    )
    user = f"""Merge the new information into the existing story summary. Keep it concise
({_summary_sentences()}), factual, in {lang}. Drop redundant wording.

Also write one short headline ({_headline_words()}) in {lang} capturing the updated story.

Existing story summary:
{old_summary}

New article summary:
{new_article_summary}

Reply with JSON: {{"summary": "...", "headline": "..."}}"""
    return system, user


def translate_story_text(title: str, summary: str, target_language: str) -> tuple[str, str]:
    """Translate a story headline + summary into the target language (sharing)."""
    system = (
        "You are a professional translator. Translate faithfully, keep the tone "
        "factual and neutral, and never add or drop facts. "
        "Reply with ONLY a valid JSON object."
    )
    user = f"""Translate the following news headline and summary into {target_language}.
Keep proper nouns (people, places, organizations) in their standard form.

Reply with JSON: {{"title": "...", "summary": "..."}}

Headline: {title}

Summary:
{summary}"""
    return system, user


def translate_article_text(text: str, target_language: str) -> tuple[str, str]:
    """Translate a chunk of an article's plain text for text-to-speech (Listen)."""
    system = (
        "You are a professional translator. Translate faithfully and completely, never "
        "summarize, add or drop content. Output ONLY the translated plain text, keeping the "
        "paragraph breaks, with no commentary, markdown or quotation marks around it."
    )
    user = f"""Translate the following text into {target_language}.
Keep proper nouns (people, places, organizations) in their standard form.

{text}"""
    return system, user


def pairwise_same_event(summary_a: str, summary_b: str) -> tuple[str, str]:
    """Gray-zone clustering confirmation (SPEC §4)."""
    system = (
        "You decide whether two news items report the same event. "
        "Reply with ONLY a valid JSON object."
    )
    user = f"""Item A:
{summary_a}

Item B:
{summary_b}

Do both items report on the SAME specific news event (not just the same topic)?

Reply with JSON: {{"same_event": true|false}}"""
    return system, user


def topic_label(headlines: list[str]) -> tuple[str, str]:
    """Name a cluster of related stories (Topic Radar). Written in SUMMARY_LANGUAGE."""
    lang = summary_language_name()
    system = (
        "You name recurring news topics for a personal news reader. "
        f"Always write in {lang}. Reply with ONLY a valid JSON object."
    )
    listing = "\n".join(f"- {h}" for h in headlines)
    user = f"""These headlines belong to one broad news topic:
{listing}

Name the topic in {lang}: a short label (2-5 words, a noun phrase, no quotes, no trailing
punctuation) that a reader would recognise as the overall subject, and a one-sentence
description of what the coverage is about.

Reply with JSON: {{"label": "...", "description": "..."}}"""
    return system, user


def topic_group_label(topic_labels: list[str]) -> tuple[str, str]:
    """Name a group of related topics (Topic Radar galaxy). Written in SUMMARY_LANGUAGE."""
    lang = summary_language_name()
    system = (
        "You name broad news categories for a personal news reader. "
        f"Always write in {lang}. Reply with ONLY a valid JSON object."
    )
    listing = "\n".join(f"- {t}" for t in topic_labels)
    user = f"""These news topics belong together in one group:
{listing}

Name the group in {lang}: a very short label (1-3 words, no quotes, no trailing punctuation)
that covers all of them, and a one-sentence description of what the group is about.

Reply with JSON: {{"label": "...", "description": "..."}}"""
    return system, user


def newsletter_clean(subject: str, body: str) -> tuple[str, str]:
    """Pass 1 of newsletter processing: delete everything that is not news.

    The body is the FULL email rendered as text where every link is a
    placeholder token ([visible text](«L42») — never the real URL, which is
    hundreds of characters of tracking junk the model doesn't need to judge
    the link's role). The model only DELETES chrome (intro, socials, sponsors,
    platform self-links); surviving placeholders are resolved back to URLs by
    code (mailnews._llm_clean_filter). Deletion-only is far more reliable for
    small models than per-link triage in one structured pass.
    """
    system = (
        "You clean up email newsletters for a personal news reader. "
        "You never add, translate or rephrase text: you only delete. "
        "Reply with ONLY the cleaned newsletter content, in the same language."
    )
    user = f"""Below is the full content of a newsletter email (subject: {subject}),
rendered as text. Each link appears as [visible text](«L42»): the «L42» token
is just a numbered reference to a web URL — never delete or modify the tokens
themselves, and never invent new ones.

Delete everything that is NOT curated news content:
- the greeting/introduction, personal notes, announcements about the newsletter
  itself (schedule, account renames, accessibility notes, thank-you lists) and
  the sign-off;
- sponsor / patron / "mécènes" credits;
- the social-media and footer block (the author's own YouTube, Twitch, Podcast,
  Instagram, TikTok, Threads, Bluesky, Discord, website links);
- any link back to the newsletter's own platform or site (Patreon, the
  author's own site) and app-download links (Google Play / App Store).

Keep ONLY the news section: each news item with its link token and the
author's description, COPIED VERBATIM (same language, same words, one item per
paragraph). Do not summarize, translate or reorder.

Newsletter content:
{body}"""
    return system, user


def newsletter_extract(
    sender: str, subject: str, items: list[tuple[str, str, str]]
) -> tuple[str, str]:
    """Map pre-filtered newsletter links to (title, verbatim intro).

    Filtering is pass 1's job (newsletter_clean): the links handed here are
    already news. items = (url, anchor_text, nearby_text) pre-extracted from
    the HTML by code — the LLM may only pick from these URLs (hallucinated
    URLs are dropped by the caller). The intro is COPIED VERBATIM from the
    newsletter (never paraphrased or invented), kept in the newsletter's own
    language ON PURPOSE: it is displayed as-is when it becomes a new story's
    summary (the LLM summary still drives embeddings/clustering per
    invariant 2).
    """
    lines = "\n".join(
        f"- URL: {url}\n  anchor: {anchor}\n  context: {context}" for url, anchor, context in items
    )
    system = (
        "You curate article links from email newsletters for a personal news reader. "
        "Reply with ONLY a valid JSON object."
    )
    user = f"""This newsletter from {sender} (subject: {subject}) points its readers at
the links below — they are already filtered down to real news items.

For each link, fill:
- "title": a short factual title for the linked article. Do NOT just copy the
  anchor when it is only a site/domain name — compose a real headline from the
  context instead;
- "intro": the EXACT sentence(s) the newsletter writes about this link, COPIED
  VERBATIM from the context below. Do NOT summarize, translate, rephrase or
  invent text — copy the newsletter's own words (you may trim the anchor text
  itself and list markers). Empty string only if the newsletter says nothing
  about the link.

Only use URLs from the list below, exactly as given.

Reply with JSON: {{"items": [{{"url": "...", "title": "...", "intro": "..."}}]}}

Links:
{lines}"""
    return system, user


def chat_answer(
    question: str,
    stories: list[tuple[int, str, str, str, str]],
) -> tuple[str, str]:
    """RAG answer over retrieved stories. Each story is
    (id, title, summary, category, last_updated_iso)."""
    lang = summary_language_name()
    system = (
        "You are the assistant of a personal news reader. Answer questions using "
        "ONLY the provided news stories — never outside knowledge. If the stories "
        "don't cover the question, say so honestly. "
        f"Always write in {lang}. Reply with ONLY a valid JSON object."
    )
    blocks = []
    for sid, title, summary, category, updated in stories:
        blocks.append(f"[Story {sid}] ({category}, updated {updated})\n{title}\n{summary}")
    context = "\n\n".join(blocks)
    user = f"""Answer the user's question in {lang}, using only these stories retrieved
from the user's news archive (2-6 sentences, factual, no opinion). Cite every story
you actually used by its id.

Reply with JSON: {{"answer": "...", "story_ids": [<ids of cited stories>]}}

Stories:
{context}

Question: {question}"""
    return system, user



def discovery_translate_term(term: str, lang_code: str) -> tuple[str, str]:
    """Translate one search term into the language of a news edition. Returns (system, user)."""
    lang = summary_language_name(lang_code)
    system = "You translate news search terms. Reply with ONLY a valid JSON object."
    user = (
        f"Translate this news search term into {lang}. Keep it short (1-3 words) and keep "
        f"proper nouns unchanged.\nTerm: {term}\n"
        'Reply with JSON: {"term": "..."}'
    )
    return system, user


def discovery_suggest_feeds(
    request: str, lang_code: str | None, country: str | None
) -> tuple[str, str]:
    """Ask for real publications covering a request. Returns (system, user)."""
    lang = summary_language_name(lang_code)
    where = f" The reader is in {country}." if country else ""
    system = (
        "You help a reader find news publications that have an RSS/Atom feed. "
        "Only name publications you are confident really exist. Reply with ONLY a valid "
        "JSON object."
    )
    user = f"""The reader is looking for: {request}
They read {lang}.{where}
List up to 10 real publications or websites that regularly publish about this, preferably in
{lang}. For each give its name, its website home page, and its feed URL only if you are sure.

Reply with JSON:
{{"suggestions": [
  {{"name": "...", "website": "https://...", "feed_url": "https://... or empty"}}
]}}"""
    return system, user


def discovery_topic_check(
    terms: list[str], title: str, description: str, headlines: list[str]
) -> tuple[str, str]:
    """Does a feed cover the requested topic? Returns (system, user)."""
    system = "You judge whether a news feed fits a topic. Reply with ONLY a valid JSON object."
    shown = "\n".join(f"- {h}" for h in headlines[:6]) or "- (none)"
    user = f"""Requested topic: {", ".join(terms)}
Feed: {title}
Description: {description or "none"}
Recent headlines:
{shown}

Does this feed regularly publish about the requested topic? Reply with JSON: {{"covers": true}}
or {{"covers": false}}"""
    return system, user
