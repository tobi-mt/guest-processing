# Social Algorithm and Attention Playbook

Source: the 16 images in `/Users/tobi/Downloads/social_media_algorithms` —
*How Algorithms Decide What Goes Viral* (8 pages) and *How the Brain Decides
What Gets Your Attention* (8 pages).

The images are treated as heuristic editorial guidance, not platform guarantees.
The implementation never fabricates facts or metrics.

## Extracted principles

1. **First-hour gate**: the first 30–90 minutes of engagement velocity decide
   whether a post stays inside the follower graph. Frame one must be clear within
   about two seconds.
2. **Signal hierarchy**: saves, thoughtful replies, quotes, shares and dwell time
   outweigh passive likes. Optimise for utility and real conversation.
3. **Negative-signal guardrail**: mutes, hides, reports and fast exits are
   penalised asymmetrically. Avoid rage-bait, insults, clickbait and click-lies.
4. **Interest-cluster clarity**: a consistent topical lane helps the ranker find
   the right first audience. Frame niche insight so an outsider can grasp it.
5. **Cross-cluster bridge**: write from earned expertise, but frame the lesson
   around a universal human tension so adjacent communities can share it.
6. **Dwell-time physics**: dense useful carousels/slides and "show more" payoffs
   earn seconds of attention; one-line platitudes do not.
7. **Bookmark ratio**: reference-grade, save-worthy structure (frames, checklists,
   diagrams, practical steps) beats applause-only content.
8. **Debate loop**: take a clear stance on a live shift or broken assumption,
   never attack a person. Productive tension invites quotes and replies.
9. **Dark-social multiplier**: people share privately what makes them look
   helpful, informed or early. Give readers social currency.
10. **Format half-life**: copy the structural mechanic, not the surface template.
    Rotate formats before banner blindness and fatigue set in.
11. **Small-account advantage**: engagement rate per impression matters more than
    raw follower size; study outlier multiples, not celebrity totals.
12. **Three durable archetypes**: reference monograph, live debate stance, insider
    receipt. Rotate them weekly instead of repeating one format.
13. **Attention biology**: contrast/salience, surprise (a change in belief),
    curiosity gaps, distinctiveness, chunking (~3–4 meaningful units), narrative
    coupling, processing fluency, and high-arousal positive emotions (awe,
    inspiration, hope) drive noticing, memory and sharing. Negative words can
    earn clicks but damage sharing, brand trust and retention.
14. **Headline and caption law**: specific facts beat generalities; the headline
    selects the audience; captions and visual framing carry disproportionate
    attention and must add information rather than repeat the headline.

## Implementation map

| Pipeline area | File | Applied principle |
| --- | --- | --- |
| Deterministic preflight scoring | `src/guest_database_manager/algorithm_playbook.py` | Two-second hook clarity, specificity, curiosity gap, three useful chunks, negative-signal risk, archetype/platform fit |
| First-hour signal score | `algorithm_playbook.first_hour_priority` | Saves/replies/shares/dwell weighted above likes; negative feedback subtracted |
| AI copy generation | `social_ai.py` | System prompt now requires specific curious hook, useful save-worthy points, no rage-bait, outside-niche readability, format adaptation |
| Opportunity ranking | `content_amplification.py` | Every opportunity carries `attention_preflight`; equal podcast scores are ordered by attention quality |
| Measurement maturity | `social_engagement.py` | Daily post signals include `post_age_hours` and `maturity_window` (`d1`, `d7`, `d28`, `later`) |
| Copy/SEO quality | `social_copy_quality.py` | Existing grounding, factual title cleaning and source-backed notes remain the guardrail |
| Artwork hierarchy | `social_artwork.py` | Existing large-readable cover hook, short subtitle, one-idea-per-slide carousel structure |
| Format rotation | `algorithm_playbook.ARCHETYPES`, `WEEKLY_MIX` | 1 reference monograph + 2 debate stances + 1 insider receipt weekly |
| Scheduling | `scheduling_intelligence.py` | Audience-local windows and recency-weighted slots remain the timing layer |

## Pre-publish 60-second check

1. Clear in two seconds?
2. Worth saving or quoting?
3. Zero cheap bait or negative-signal triggers?
4. Readable outside our niche?
5. Does the ending deliver the promise made by the hook?
