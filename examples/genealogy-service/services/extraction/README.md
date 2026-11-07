# genealogy-extraction — B-03

Independent Python 3.12+ baseline. Install from repository root:

```powershell
python -m pip install ./examples/genealogy-service/services/extraction
```

`BaselineExtractor.extract(ExtractionRequest(...))` returns typed `ExtractionResult` v1.0:
request, UTF-8 text SHA-256, extractor version, PersonMention/FactAssertion-compatible objects,
exact source quotes, character offsets and declared limitations. `Extractor` is a Protocol for
later NLP/LLM implementations; no model, paid API, training or network is required.

Rules recognize three-token Cyrillic full names with a patronymic, preserving ѣ/і/ѳ/ѵ/ъ and
original case. Same name at another position is a separate mention; person_id stays null.
Only explicit same-line statements after a name produce proposed facts: birth/death date,
labeled birthplace/deathplace/residence, explicitly labeled sex, age, occupation/estate.
No sex is guessed from a name, no birth year is derived from age, no genealogy is inferred.
Unknown fields yield no invented assertion. Dates remain in the source calendar and spelling;
`около` is approximate, a year interval preserves bounds. No silent Gregorian conversion.
Exact contradictory values for one mention/predicate refer to each other; approximate/range
alternatives are retained without pretending they are proven contradictions. Other mentions
and prior artifact versions remain separate and are never merged or overwritten.

Confidence 0.5 is an explicitly uncalibrated rule score required by the shared schemas, not an
accuracy measurement. `exact` means the text says this value without an approximation marker,
not that the historical assertion or OCR is verified. Every fact remains `proposed`.

Limits: missing names/patronymics, initials, inflected names, OCR errors, tables, unlabeled places,
multiline biographies and complex negation/context will be missed or need review. Regex full-name
shape is not a linguistic proof of a person. The claimed name's following line segment is limited
to 600 characters; text request limit is 2 million characters. Source text is never normalized.
Recall and the 75% threshold have NOT been measured on an agreed real control sample.

IDs bind the input artifact, page/document, rule and text span; reruns on another corrected
artifact get new IDs. ExtractionResult validates text hash, source identity, spans/quotes and
fact dependencies. Future C must consume proposed data and explicit dependencies; this package
contains no person identity resolution, relationship or tree algorithms.
