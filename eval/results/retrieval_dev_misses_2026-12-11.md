# Dev retrieval: why the baseline misses 8 answerable questions (2026-12-11)

Read-only analysis of the **dev** split only. Baseline: **vector / small / collapse on** (D-030). Source: `retrieval_dev_with_context_2026-12-11.json` (commit 308f365) plus a read-only rerun of the same baseline search at depth 50, because the results file stores only the top 10. Query vectors came from the disk cache: 22 hits, 0 misses, 0 API calls. test.jsonl was not opened. No code, rule or setting was changed.

Reproducible: `cd backend && uv run python ../scripts/dev_miss_analysis.py` prints the depth-50 data behind this file (ranks, top 3, overlaps, hybrid detail) as JSON. It loads dev questions only, makes zero API calls (a query-cache miss stops it) and stops if its top 10 differs from the committed results. The labels and notes below were written by hand from that output.

Check: for all 10 questions below, the rerun's top 10 equals the committed top 10 exactly (vector run, and the hybrid run for G001 and G016).

How to read: *rank* is the rank in the collapsed baseline list (k = 50). *Chars* is how many characters of the quote a chunk holds (a hit needs half). "Vector rank" for chunks outside the top 50 is the exact count over all small chunks embedded with the model.

## Questions the baseline does not find (recall@10 < 1)

### G003 (single): What happened to the crop duster at Kenmare in North Dakota?

Expected report(s): CEN12LA344

**1. Evidence quote(s) and 2. rank of the best hitting chunk in the top 50**

- CEN12LA344: "The pilot aborted the takeoff about halfway down the runway without dumping the load of agricultural applicant."  
  rank: **not in top 50**
- CEN12LA344: "With about 400 feet of runway remaining, the pilot applied reverse thrust, and the airplane ground looped."  
  rank: **not in top 50**

**3. Top 3 retrieved**

| rank | report | section | first 150 characters |
|---|---|---|---|
| 1 | CEN12LA344 | Aviation Investigation Final Report | Location: Kenmare, North Dakota Accident Number: CEN12LA344 Date & Time: June 4, 2012, 09:30 Local Registration: N4547Q Aircraft: Air Tractor AT401 Ai |
| 2 | CEN12LA344 | History of Flight | Takeoff-rejected takeoff Collision with terr/obj (non-CFIT) On June 4, 2012, about 0930 central daylight time, an Air Tractor Inc AT-401, N4547Q, impa |
| 3 | CEN12LA344 | Airport Information | Airport: Kenmare Municipal Airport 7K5 Runway Surface Type: Asphalt Airport Elevation: 1962 ft msl Runway Surface Condition: Dry Runway Used: 26 IFR A |

**4. Label: (a) evidence chunk exists but ranked 11 or lower.** The quote sits whole (111/111 and 106/106 chars) in CEN12LA344 chunk 1 (Analysis), vector rank 122 of all small chunks; 5 of the top 10 are CEN12LA344 chunks (header, History of Flight, airport, aircraft data).

Note: Rank 2 (chunk 5) says the same event in other words: "The pilot aborted the takeoff after he thought the airplane performance was degraded, and the airplane ground looped." It holds only 31 of the 111 quote characters, so it is not a hit.

### G006 (single): Why did the Cessna 207 crash on approach to Matinicus Island?

Expected report(s): ERA12FA007

**1. Evidence quote(s) and 2. rank of the best hitting chunk in the top 50**

- ERA12FA007: "The evidence is consistent with the airplane’s encounter with a gusty crosswind that led to the airplane’s right bank and the pilot’s loss of control, resulting in an accelerated stall."  
  rank: **11**

**3. Top 3 retrieved**

| rank | report | section | first 150 characters |
|---|---|---|---|
| 1 | ERA12FA007 | HISTORY OF FLIGHT | On October 5, 2011, about 1730 eastern daylight time, a Cessna 207A, N70437, registered to Waters Aero-Marine, Inc., operated by Penobscot Island Air, |
| 2 | ERA12FA007 | Aviation Investigation Final Report | Location: Matinicus Island, Maine Accident Number: ERA12FA007 Date & Time: October 5, 2011, 17:30 Local Registration: N70437 Aircraft: Cessna 207A Air |
| 3 | ERA12FA007 | Meteorological Information and Flight Plan | Conditions at Accident Site: Visual (VMC) Condition of Light: Dusk Observation Facility, Elevation: RKD,56 ft msl Distance from Accident Site: 15 Naut |

**4. Label: (a) evidence chunk exists but ranked 11 or lower.** The quote sits whole (185/185) in ERA12FA007 chunk 3 (Analysis) at rank 11; all 10 top slots are other ERA12FA007 chunks (header, history, weather, airport, aircraft data, Analysis chunk 1, Probable Cause chunk 4).

Note: Rank 9 (chunk 4, Probable Cause) says the same cause in other words: "The pilot’s failure to maintain airplane control during the approach after encountering a gusty crosswind, which resulted in an accelerated stall". It does not hold the golden quote, so it is not a hit.

### G012 (single): Where did the Cessna 305 end up after the pilot gave up on the go-around at Sioux Falls?

Expected report(s): CEN22LA245

**1. Evidence quote(s) and 2. rank of the best hitting chunk in the top 50**

- CEN22LA245: "The airplane entered waist-high grass and the left main landing gear collapsed in the soft soil."  
  rank: **14**

**3. Top 3 retrieved**

| rank | report | section | first 150 characters |
|---|---|---|---|
| 1 | CEN22LA245 | Aviation Investigation Final Report | Location: Sioux Falls, South Dakota Accident Number: CEN22LA245 Date & Time: June 10, 2022, 16:23 Local Registration: N201FM Aircraft: Cessna 305 Airc |
| 2 | CEN22LA245 | Meteorological Information and Flight Plan | Conditions at Accident Site: Visual (VMC) Condition of Light: Day Observation Facility, Elevation: KFSD,1427 ft msl Distance from Accident Site: 1 Nau |
| 3 | CEN22LA245 | Airport Information | Airport: Joe Foss Field Airport FSD Runway Surface Type: Asphalt;Concrete Airport Elevation: 1429 ft msl Runway Surface Condition: Dry Runway Used: 21 |

**4. Label: (a) evidence chunk exists but ranked 11 or lower.** The quote sits whole (96/96) in CEN22LA245 chunk 1 (Analysis) at rank 14; ranks 1 to 3 are the report's header, weather and airport data chunks.

### G017 (single): How experienced was the Caravan pilot who crashed near Pierson, and was he instrument rated?

Expected report(s): ERA25FA119

**1. Evidence quote(s) and 2. rank of the best hitting chunk in the top 50**

- ERA25FA119: "Although he had accumulated more than 8,600 total flight hours, he did not hold an instrument rating."  
  rank: **28**

**3. Top 3 retrieved**

| rank | report | section | first 150 characters |
|---|---|---|---|
| 1 | ANC10FA064 | Pilot Information | The 38 year old pilot held a commercial pilot certificate with airplane single-engine land, multiengine land, single-engine sea, and instrument airpla |
| 2 | CEN12LA344 | Pilot Information | Certificate: Commercial Age: 43,Male Airplane Rating(s): Single-engine land Seat Occupied: Center Other Aircraft Rating(s): Restraint Used: Instrument |
| 3 | ANC15FA032 | Pilot Information | Certificate: Commercial Age: 47,Male Airplane Rating(s): Single-engine land; Single-engine sea; Multi-engine land Seat Occupied: Left Other Aircraft R |

**4. Label: (b) top results come from the wrong report.** No ERA25FA119 chunk is in the top 10: all 10 are pilot sections (9 "Pilot Information", 1 "PERSONNEL INFORMATION") of 7 other reports (ANC10FA064, CEN12LA344, ANC15FA032 x3, DEN08LA150, WPR18FA186, WPR19FA096, ERA12FA007). The question's words (experienced, instrument rated) match the NTSB template's pilot section, which every report has; this is template text, not a repeated report (D-027). The evidence chunk (Analysis, 101/101) is at rank 28.

### G023 (single): How many hours had the Skymaster pilot at Gold Hill flown in that airplane since his new employer hired him?

Expected report(s): WPR22FA256

**1. Evidence quote(s) and 2. rank of the best hitting chunk in the top 50**

- WPR22FA256: "he was recently hired by the accident operator and had accumulated about 3.5 total hours in the accident airplane since he was hired."  
  rank: **46**

**3. Top 3 retrieved**

| rank | report | section | first 150 characters |
|---|---|---|---|
| 1 | WPR22FA256 | Pilot Information | Flight Time: (Estimated) 550 hours (Total, all aircraft), 3.5 hours (Total, this make and model) The pilot was hired by the operator as a private cont |
| 2 | ANC15FA032 | Pilot Information | and 94 hours, respectively. The pilot was hired on June 9, 2010. The pilot completed an airman competency/proficiency check flight under Title 14 CFR  |
| 3 | ANC15FA032 | Pilot Information | 8 hours (Last 24 hours, all aircraft) The pilot, age 47, held a commercial pilot certificate with an airplane single and multi-engine land rating. The |

**4. Label: (a) evidence chunk exists but ranked 11 or lower.** The quote sits whole (133/133) in WPR22FA256 chunk 4 (Analysis) at rank 46.

Note: Rank 1 is WPR22FA256 chunk 14 (Pilot Information), which states the same fact: "he had flown the accident airplane for a total of 3.5 hours" and "was hired by the operator ... about 6 weeks before the accident". It does not hold the golden quote, so it is not a hit.

### G029 (multi): Which of these accidents were midair collisions?

Expected report(s): CEN23FA333, LAX08FA265

**1. Evidence quote(s) and 2. rank of the best hitting chunk in the top 50**

- CEN23FA333: "A gyroplane and helicopter collided midair while maneuvering for landing in day visual meteorological conditions."  
  rank: **8**
- LAX08FA265: "The data depict the two airplanes converging perpendicular to one another and colliding about 5 nautical miles northwest of the airport at an altitude of about 9,800 feet msl"  
  rank: **12**

**3. Top 3 retrieved**

| rank | report | section | first 150 characters |
|---|---|---|---|
| 1 | CEN23FA333 | History of Flight | Approach (A1) Midair collision (Defining event) Maneuvering (A2) Midair collision On July 29, 2023, about 1227 central daylight time (CDT), a Rotorway |
| 2 | LAX08FA265 | Aviation Investigation Final Report | Location: Rock Springs, Wyoming Accident Number: LAX08FA265 Date & Time: August 10, 2008, 12:23 Local Registration: N8341 Aircraft: Cirrus Design Corp |
| 3 | LAX08FA265 | HISTORY OF FLIGHT | On August 10, 2008, about 1223 mountain daylight time, a Cessna R172K, N758NH, and a Cirrus SR22, N8341, collided in midair about 5 nautical miles nor |

**4. Label: (a) evidence chunk exists but ranked 11 or lower.** CEN23FA333 is hit at rank 8. The LAX08FA265 quote sits whole (174/174) in chunks 2 and 55 (Analysis, the two copies, D-027); chunk 55 is at rank 12, chunk 2 is removed by collapse as its near-duplicate.

Note: 6 of the top 10 are LAX08FA265 chunks from both copies (0, 7, 53, 54, 60, 61). Rank 3 (chunk 61) says "a Cessna R172K, N758NH, and a Cirrus SR22, N8341, collided in midair": the fact, in other words, not a hit.

### G037 (multi): Which airplanes flipped over after the pilot put them down in a field?

Expected report(s): DEN08LA150, ERA10CA276, ERA16LA130

**1. Evidence quote(s) and 2. rank of the best hitting chunk in the top 50**

- DEN08LA150: "The pilot landed the airplane in a field and the airplane nosed over during the landing"  
  rank: **16**
- ERA10CA276: "The nose gear separated on contact, resulting in the airplane nosing over and coming to rest inverted."  
  rank: **2**
- ERA16LA130: "The airplane touched down in the field, nosed over, and came to rest inverted."  
  rank: **1**

**3. Top 3 retrieved**

| rank | report | section | first 150 characters |
|---|---|---|---|
| 1 | ERA16LA130 | History of Flight | verify that the spray system was operating without anomaly. He performed a preflight inspection of the airplane, noted that it "had fuel," and was "go |
| 2 | ERA10CA276 | Analysis | The pilot stated that he and his passenger were practicing short-field landings at multiple airports. After completing a full stop, he taxied back to  |
| 3 | CEN12LA344 | Aviation Investigation Final Report | Location: Kenmare, North Dakota Accident Number: CEN12LA344 Date & Time: June 4, 2012, 09:30 Local Registration: N4547Q Aircraft: Air Tractor AT401 Ai |

**4. Label: (a) evidence chunk exists but ranked 11 or lower.** ERA16LA130 is hit at rank 1 and ERA10CA276 at rank 2. The DEN08LA150 quote sits whole (87/87) in chunk 1 (Analysis) at rank 16; two other DEN08LA150 chunks are in the top 10 (chunk 11 at rank 5, chunk 0 at rank 7).

Note: The question says "flipped over" and all three reports say "nosed over"; the other two were still found, so the wording is not shown to be the cause.

### G038 (multi): Which accidents happened on flights carrying cargo?

Expected report(s): ANC10FA064, ERA12FA007

**1. Evidence quote(s) and 2. rank of the best hitting chunk in the top 50**

- ANC10FA064: "the pilot announced his inbound position near Ship Island, en route to the operator's airport dock, with 640 pounds of cargo."  
  rank: **18**
- ERA12FA007: "The pilot departed with an adequate supply of fuel for the intended 15-minute cargo flight to a nearby island."  
  rank: **not in top 50**

**3. Top 3 retrieved**

| rank | report | section | first 150 characters |
|---|---|---|---|
| 1 | ERA19FA184 | History of Flight | Maneuvering-low-alt flying Miscellaneous/other (Defining event) On May 29, 2019, at 1115 eastern daylight time, a Mooney M20J, N201DG, was destroyed w |
| 2 | ANC21LA073 | History of Flight | Enroute Loss of control in flight (Defining event) On August 16, 2021, about 1452 Alaska daylight time, a Cessna 208B, N97HA, was substantially damage |
| 3 | ANC21LA073 | Aviation Investigation Final Report | Location: Fairbanks, Alaska Accident Number: ANC21LA073 Date & Time: August 16, 2021, 14:52 Local Registration: N97HA Aircraft: Cessna 208 Aircraft Da |

**4. Label: (b) top results come from the wrong report.** Ranks 1 to 3 are ERA19FA184 and ANC21LA073 (twice). Neither report contains "cargo" or "freight": a search over all small chunks finds these words only in ANC10FA064 (chunk 9) and ERA12FA007 (chunks 1, 7, 28), so the expected list is complete. The ANC10FA064 quote (125/125, chunk 9) is at rank 18; the ERA12FA007 quote (110/110, chunk 1, Analysis) is at vector rank 52, not in the top 50.

Note: Rank 4 is ERA12FA007 chunk 7, which says "domestic cargo flight": the fact, in other words, not a hit.

## G001 and G016: found by vector, lost by hybrid

Hybrid = RRF with k = 60 over the vector top 50 and the keyword top 50. A chunk in only one list scores 1/(60+rank); a chunk in both lists scores two such terms. So vector rank 1 alone gives 1/61 = 0.0164, while vector rank 14 plus keyword rank 1 gives 1/74 + 1/61 = 0.0299.

### G001: Why did the Beaver floatplane crash near Ketchikan in 2010?

- Evidence chunk: ANC10FA064 chunk 4 (Probable Cause and Findings).
- **Vector rank 9, hybrid rank 20.** Keyword rank: not in the keyword top 50.
- Chunks above it in hybrid (19), with the question stems each matched:

| hybrid rank | report | chunk | section | vector rank | keyword rank | matched stems |
|---|---|---|---|---|---|---|
| 1 | ANC10FA064 | 0 | Aviation Investigation Final Report | 1 | 2 | 2010, beaver, ketchikan |
| 2 | ANC10FA064 | 7 | HISTORY OF FLIGHT | 2 | 1 | 2010, beaver, ketchikan |
| 3 | ANC10FA064 | 34 | Aircraft and Owner/Operator Information | 3 | 3 | 2010, beaver |
| 4 | ANC10FA064 | 9 | HISTORY OF FLIGHT | 6 | 6 | ketchikan, near |
| 5 | ANC10FA064 | 8 | HISTORY OF FLIGHT | 5 | 9 | ketchikan |
| 6 | ANC10FA064 | 19 | METEOROLOGICAL INFORMATION | 7 | 11 | ketchikan |
| 7 | ANC10FA064 | 11 | HISTORY OF FLIGHT | 8 | 10 | ketchikan |
| 8 | ANC10FA064 | 10 | HISTORY OF FLIGHT | 10 | 12 | ketchikan |
| 9 | ANC10FA064 | 35 | Meteorological Information and Flight Plan | 12 | 15 | ketchikan |
| 10 | ANC10FA064 | 37 | Administrative Information | 13 | 14 | ketchikan |
| 11 | ANC10FA064 | 18 | AIRCRAFT INFORMATION | 11 | 18 | 2010 |
| 12 | ANC10FA064 | 15 | HISTORY OF FLIGHT | 18 | 13 | ketchikan |
| 13 | ANC10FA064 | 27 | MEDICAL AND PATHOLOGICAL INFORMATION | 22 | 16 | 2010 |
| 14 | ANC10FA064 | 33 | Pilot Information | 34 | 32 | 2010 |
| 15 | ANC10FA064 | 3 | Analysis | 4 | - | - |
| 16 | ERA12FA007 | 11 | HISTORY OF FLIGHT | - | 4 | crash, near |
| 17 | ERA12FA007 | 10 | HISTORY OF FLIGHT | - | 5 | crash, near |
| 18 | ANC15FA032 | 28 | SEARCH & RESCUE | - | 7 | crash |
| 19 | ERA12FA007 | 7 | HISTORY OF FLIGHT | - | 8 | crash |

### G016: Why was the ag plane at Myakka flying when its engine quit?

- Evidence chunk: ERA16LA130 chunk 1 (Analysis).
- **Vector rank 1, hybrid rank 16.** Keyword rank: not in the keyword top 50.
- Chunks above it in hybrid (15), with the question stems each matched:

| hybrid rank | report | chunk | section | vector rank | keyword rank | matched stems |
|---|---|---|---|---|---|---|
| 1 | ERA16LA130 | 0 | Aviation Investigation Final Report | 4 | 3 | engin, myakka |
| 2 | DEN08LA150 | 7 | HISTORY OF FLIGHT | 14 | 1 | engin, quit |
| 3 | WPR22FA256 | 2 | Analysis | 12 | 8 | engin, fli |
| 4 | ERA16LA130 | 14 | Meteorological Information and Flight Plan | 17 | 5 | myakka |
| 5 | CEN12LA344 | 9 | Aircraft and Owner/Operator Information | 22 | 2 | ag, engin |
| 6 | ERA16LA130 | 6 | History of Flight | 21 | 6 | myakka |
| 7 | WPR19FA096 | 1 | Analysis | 18 | 9 | engin, fli |
| 8 | CEN12LA344 | 6 | History of Flight | 20 | 11 | engin, fli |
| 9 | WPR22FA256 | 12 | History of Flight | 27 | 7 | engin, fli |
| 10 | WPR22FA256 | 1 | Analysis | 37 | 12 | engin, fli |
| 11 | WPR19FA096 | 2 | Analysis | 9 | 50 | engin |
| 12 | ANC10FA064 | 3 | Analysis | 32 | 28 | fli |
| 13 | ANC10FA064 | 1 | Analysis | 40 | 43 | fli |
| 14 | ERA25FA119 | 1 | Analysis | 45 | 45 | fli |
| 15 | WPR19FA096 | 29 | Additional Information | 43 | 48 | engin |

- **G001:** the 19 chunks above it are 14 other ANC10FA064 chunks that hold "ketchikan", "2010" or "beaver" (in both lists), ANC10FA064 chunk 3 (Analysis, vector rank 4, vector list only), plus ERA12FA007 chunks 10, 11 and 7 and ANC15FA032 chunk 28, which match only "crash" / "near" (keyword ranks 4, 5, 7, 8). The Probable Cause chunk is not in the keyword top 50, so it gets only one RRF term.
- **G016:** the evidence chunk is vector rank 1. Chunks matching "engin", "fli", "quit", "ag" or "myakka" pass it: DEN08LA150 chunk 7 (keyword rank 1, "engine" + "quit"), CEN12LA344 chunk 9 (keyword rank 2, "ag" from "Northern Ag Service" + "engin"), and several WPR22FA256 / WPR19FA096 Analysis chunks matching "engin" + "fli". These are common words in accident reports.

## Summary of labels

| label | questions |
|---|---|
| (a) evidence chunk exists, ranked 11 or lower | G003 (122), G006 (11), G012 (14), G023 (46), G029 LAX08FA265 (12), G037 DEN08LA150 (16): 6 |
| (b) top results from the wrong report | G017 (template pilot sections of 7 other reports), G038 (history and header chunks of ERA19FA184 and ANC21LA073, which never mention cargo): 2 |
| (c) quote split across two chunks | none: every golden quote of these 8 questions sits whole in at least one chunk |
| (d) question wording does not match | none shown as the main cause (G037 "flipped" vs "nosed over" is a mismatch, but the other two reports with the same wording were found) |

Patterns seen in the data (counts from the 8 questions above):
- **The missed quotes:** 10 quotes are not in the top 10 (G003 has two, in the same chunk). 9 of the 10 are in an Analysis chunk; the exception is G038 ANC10FA064 (History of Flight). G001's quote is in Probable Cause. The chunks above it are often the same report's header, data-table or narrative chunks: the right report is in the top 3 for G003, G006, G012, G023 and G029.
- **The same fact sits in the top 10 in other words** for 5 questions: G003 (rank 2), G006 (rank 9), G023 (rank 1), G029 LAX08FA265 (rank 3), G038 ERA12FA007 (rank 4). The hit rule counts only the one golden quote, so strict recall@10 counts these as misses. If the answer model can use these chunks, the baseline's strict recall understates what it gives the model.
- **Within the top 50:** 7 of the 10 missed quotes are at ranks 11 to 46. Three are not: both G003 quotes (rank 122, same chunk) and G038 ERA12FA007 (rank 52).
- **Hybrid** loses G001 and G016 because chunks that match common words (crash, near, engine, fly) or place names get two RRF terms, and the evidence chunk gets one.

## Possible fixes (none applied)

Each of these was suggested by the dev results. Under D-030 the test split decides only once; any change chosen now has to be fixed before that run, and the dev numbers above can no longer show it is better without bias.

1. **Golden set: allow more than one evidence passage per fact** (G003, G006, G023, G029, G038). This changes how recall is measured, not retrieval. It would need a D-030 entry and a new frozen test hash, and the same rule would apply to test questions written before any test result.
2. **Rerank the top 50** (a cross-encoder or an LLM scoring each chunk against the question). It could only lift the 7 missed quotes already inside the top 50; it costs extra calls or a local model, and Phase 5 left reranking out.
3. **Give the answer model more chunks (k = 20).** 5 of the 10 missed quotes are at ranks 11 to 18 (G006, G012, G029, G037, G038 ANC). The cost is more prompt tokens per question under the free-tier limits.
4. **Section-aware ranking:** boost Analysis / Probable Cause chunks, or lower the weight of header and data-table chunks. This is aimed at the pattern above, but it is a hand-tuned rule fitted on 8 dev questions.
5. **Hybrid fusion:** weight the keyword list lower, or count only rare keyword stems, so common words do not give a second RRF term (G001, G016). This does not change the baseline, which is vector only.
6. **Multi questions:** limit chunks per report in the top 10, so one report (G029: 6 of 10 from LAX08FA265) leaves room for others. This would not help single questions, whose answer is in one report.

## Correction (2026-12-11): identifying words do not separate misses from hits

A follow-up read-only check looked at the 14 answerable single questions' identifying words (place names, aircraft type, year) and asked whether they appear in the text that was embedded for the evidence chunk (`context + blank line + chunk text`, matched against `embed_hash`; the context is only `ACCIDENT_NUMBER | Section`).

- All 5 single misses (G003, G006, G012, G017, G023) have no identifying word in the evidence chunk's embedded text. The words appear only elsewhere in the report (mostly the header chunk) or not at all.
- **7 of the 9 found single questions have no identifying word there either** (G001, G002, G005, G007, G008, G010, G016). Only G004 and G028 have one.
- The 5 multi questions are list questions with no identifying words.

So this check does **not** separate misses from hits. Missing accident context in the evidence chunk is **not a proven cause** of the misses, and it is not one of the labels above. This was a one-off check; its script was not committed.
