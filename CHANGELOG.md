# Changes / Изменения

## 0.3.0

- Noise-relative acoustic evidence before recognition; quiet speech supported without modifying original recording.
- Duration-aware reconciliation of short speaker segments in auto mode; fixed participant count retained.
- Mic captions do not stretch across large acoustic pauses; bounded retry for unrepresented short voiced islands.
- Expanded evidence-linked protocol coverage, exact quotation and context for rejected alternatives, bounded balanced selection across long meetings.
- Preserve estimated overlap warnings across global clustering and fixed speaker counts; label speakers conditional, not acoustic source separation. Keep whole dictionary replacements even across estimated speaker boundaries.
- Compact timestamp-indexed protocol selection, protect explicit obligations, refusals and proposal/rejection pairs; no generated facts.
- Optional offline GigaAM v3 RNNT INT8 for Russian, explicit 229 MB verified download, selectable in settings and per reprocessing; the standard Zipformer remains unchanged. Prior transcript and summary remain revisions; no silent fallback, automatic download, or replacement of edited notes.
- Experimental benchmark: GigaAM plain WER 14.66% vs 18.07% (complex), 5.52% vs 6.98% and 4.32% vs 5.76% (two independent simpler cases), but 30.00% vs 23.33% (quiet/noisy). These are synthetic cases using the same processing chunks and cached speaker segmentation, not general accuracy guarantees.
- Optional local second-model review for completed recordings: bounded prioritized windows, conservative numeric/unit/identifier/negation comparison, exact original and alternate text, time jump, explicit manual edit or ignore. Quick 180s/48 windows, optional expanded 600s/128 windows; show skipped/invalid scope. No automatic corrections, no network audio, no forced optional model download or default engine change. Source SHA and transcript identity checked; stale review cannot edit, previous revisions and summary preserved for manual edits; cancellations retain previous valid review.
- Number/technical-unit verification against audio remains necessary; agreement between two models is not proof of accuracy.

## 0.2.0-alpha

- Timeline, transcript editing, bookmarks, search, responsive controls.
- Durable recording journal and recovery, repeatable processing, safe cancellation.
- Explicit application-only recording, improved ASR timing and speaker grouping.
- Verified model files, preserved corrupt settings, evidence-linked summaries, no credential forwarding on redirects.
- Locked Windows dependencies and documented third-party notices.

Experimental alpha; see README for validation limits and unsigned installation.

## 0.1.0-alpha

Initial experimental Windows build.
