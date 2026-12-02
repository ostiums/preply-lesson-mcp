from preply_mcp.insights import format_insights


def test_full_page_structure_and_appended_strengths():
    raw = """A sample lesson
Lesson Insights
Shared
Recap
Grammar
Vocabulary
Pronunciation
Homework
English, Sample Tutor
·
Jan 2, 10:00 – 10:50
A sample lesson
Speaking time
You
8
Sample Tutor
32 min (61%)
21 min (39%)
Today's focus
Describing objects
Explore descriptions.
Topics discussed
1
Colours
Discussed shades.
2
Shapes
Compared circles.
Show less
Grammar
Complete 3 lessons to unlock your first grammar score.
Grammar
Description patterns
Used adjectives.
What you can improve1
What you did well1
You said
The object blue.
Correction
The object is blue.
Verb form
Tutor feedback
Add a linking verb.
Was this grammar feedback helpful?
6
Show less
Vocabulary
Key vocabulary
azure
B2 • Adjective
scarlet
B1 • Adjective
Was the key vocabulary helpful?
Synonyms
You said
The object is large.
Synonym
The object is big.
Were these synonyms helpful?
13
Show less
Speaking
Complete 3 lessons to unlock your first speaking score.
Pronunciation
Practise sounds.
... azure ...
You
Example
Was this speaking feedback helpful?
4
Show less
Homework
Practice before your next lesson with Sample Tutor
0/1
0 of 1 exercise completed
From Preply
Choosing a colour
Grammar • 3 min
Start homework
Schedule your next lesson with Sample Tutor to keep learning.
Schedule now
See how far you've come
Keep track of your insights.
See all progress
Speaking time
Vocabulary size
What you did well1
You said
The circle is round.
Verb form
Good linking verb.
"""
    result = format_insights(raw, "A sample lesson", "2026-01-02")
    assert result.startswith("# A sample lesson\n\nLesson insights · 2026-01-02\n")
    assert "Language: English\nTutor: Sample Tutor\nLesson time: Jan 2, 10:00 – 10:50" in result
    assert "1. **Colours**" in result and "2. **Shapes**" in result
    assert "- You said: The object blue.\n  Correction: The object is blue.\n  Category: Verb form\n  Explanation: Add a linking verb." in result
    assert "- azure — B2 • Adjective\n- scarlet — B1 • Adjective" in result
    assert "- The object is large. → The object is big." in result
    assert "- ... azure ..." in result
    assert "- Choosing a colour — Grammar • 3 min" in result
    assert result.index("### What you did well") < result.index("## Vocabulary")
    assert "  Feedback: Good linking verb." in result
    assert "Speaking time (as displayed): 32 min (61%) · 21 min (39%)" in result
    assert "You: 32" not in result and "Sample Tutor: 21" not in result
    for noise in [ "What you did well1", "helpful?", "Show less", "Start homework", "Schedule now", "Complete 3", "Example", "Vocabulary size", "Explanation: 6", "  13", "0/1"]:
        assert noise not in result


def test_trial_goal_and_recommendations_are_preserved():
    raw = """Your learning goal
Explain designs
Discuss work with confidence.
Based on your trial lesson
How your tutor can help you reach your goal
1
Rehearsal
Practise explanations.
2
Feedback
Review examples.
Insights from your lesson
Today's focus
Clear descriptions
Homework
From Preply
From your last lesson
Practice • 3 min
"""
    result = format_insights(raw, "Trial")
    assert "### Your learning goal\n\nExplain designs" in result
    assert "Based on your trial lesson" in result
    assert "1. **Rehearsal**\n\nPractise explanations." in result
    assert "2. **Feedback**\n\nReview examples." in result
    assert "- From your last lesson — Practice • 3 min" in result
    assert "Lesson insights ·" not in result


def test_partial_cards_and_unknown_text_survive_without_invented_pairs():
    raw = """Original lesson feedback.
A new insight category
Retain this future feedback.
Grammar
You said
Incomplete sentence.
Vocabulary
Key vocabulary
unrated word
Synonyms
You said
Unpaired example.
Synonym
Homework
Custom exercise instructions.
"""
    result = format_insights(raw, "Legacy")
    for content in ["Original lesson feedback.", "A new insight category", "Retain this future feedback.", "Incomplete sentence.", "unrated word", "Unpaired example.", "Custom exercise instructions."]:
        assert content in result
    assert "Correction:" not in result
    assert "→" not in result
    assert "Category:" not in result


def test_correction_explanation_is_not_guessed_to_be_a_category():
    result = format_insights("Grammar\nYou said\nThis work.\nCorrection\nThis works.\nUse singular agreement.\n", "Example")
    assert "Explanation: Use singular agreement." in result
    assert "Category:" not in result


def test_unknown_vocabulary_metadata_is_preserved():
    result = format_insights("Vocabulary\nKey vocabulary\nnovel term\nAdvanced • Phrase\nAdditional context.\n", "Example")
    assert "novel term" in result
    assert "Advanced • Phrase" in result
    assert "Additional context." in result


def test_grammar_strengths_only_keeps_explicit_categories():
    result = format_insights("Grammar\nWhat you did well1\nYou said\nA complete sentence.\nThis explanation has no category.\n", "Example")
    assert "### What you did well" in result
    assert "Feedback: This explanation has no category." in result
    assert "Category:" not in result


def test_numeric_lesson_content_is_preserved_outside_ui_counters():
    result = format_insights("Grammar\nYou said\n42\nCorrection\nForty-two.\nVocabulary\nAn unusual numeric example\n123\n", "Numbers")
    assert "You said: 42" in result
    assert "Correction: Forty-two." in result
    assert "123" in result


def test_real_sections_do_not_get_mistaken_for_a_navigation_bar():
    result = format_insights("Recap\nA useful recap.\nGrammar\nAn explanation.\nHomework\nAn exercise.\n", "Example")
    assert "A useful recap." in result
    assert "An explanation." in result
    assert "An exercise." in result


def test_unknown_lines_around_header_metadata_survive():
    raw = """Example
Lesson Insights
Recap
Grammar
Vocabulary
Pronunciation
Homework
December 2, 2026
Rescheduled by tutor
English, Sample Tutor
·
Dec 2, 10:00 – 10:50
Example
Today's focus
Description
"""
    result = format_insights(raw, "Example")
    assert "December 2, 2026" in result
    assert "Rescheduled by tutor" in result
    assert "Language: December 2" not in result
    assert "Tutor: 2026" not in result
    assert "Language: English" in result and "Tutor: Sample Tutor" in result


def test_unknown_content_after_stats_and_progress_is_preserved():
    raw = """Speaking time
You
8
32 min (61%)
21 min (39%)
A new insight heading
Keep this analysis.
See how far you've come
Keep track of your insights, stats, and see your progress over time all in one place.
See all progress
Vocabulary size
An unknown footer insight
Keep this too.
"""
    result = format_insights(raw, "Example")
    assert "Speaking time (as displayed): 32 min (61%) · 21 min (39%)" in result
    for content in ["A new insight heading", "Keep this analysis.", "An unknown footer insight", "Keep this too."]:
        assert content in result
    assert "See all progress" not in result


def test_fraction_quotes_are_not_homework_progress():
    raw = """Grammar
You said
1/2
Correction
One half.
Homework
1/2
1 of 2 exercises completed
A useful exercise.
"""
    result = format_insights(raw, "Example")
    assert "You said: 1/2" in result
    assert result.count("1/2") == 1
    assert "1 of 2" not in result


def test_section_names_can_be_vocabulary_words():
    raw = "Vocabulary\nKey vocabulary\nSpeaking\nB1 • Noun\nGrammar\nB2 • Noun\nHomework\nA2 • Noun\n"
    result = format_insights(raw, "Example")
    for word, level in [("Speaking", "B1"), ("Grammar", "B2"), ("Homework", "A2")]:
        assert f"- {word} — {level} • Noun" in result


def test_explicit_active_strengths_and_alternate_corrections_with_split_counts():
    raw = """Grammar
What you can improve
1
What you did well
1
You said
It is useful.
Verb form
Good agreement.
Homework
Read the notes.
"""
    result = format_insights(raw, "Example", alternate_grammar=(
        "What you did well\n1", "What you can improve\n1",
        "You said\nThis work.\nCorrection\nThis works.\nVerb form\nUse singular agreement.",
    ))
    grammar = result.split("## Grammar", 1)[1].split("## Homework", 1)[0]
    assert "### What you did well\n\n- You said: It is useful." in grammar
    assert "Feedback: Good agreement." in grammar
    assert "### What you can improve\n\n- You said: This work." in grammar
    assert "Correction: This works." in grammar
    assert "\n1\n" not in grammar


def test_explicit_active_corrections_and_alternate_strengths():
    raw = "Grammar\nWhat you can improve1\nWhat you did well1\nYou said\nThis work.\nCorrection\nThis works.\nVerb form\nUse singular agreement.\n"
    result = format_insights(raw, "Example", alternate_grammar=(
        "What you can improve1", "What you did well1",
        "You said\nIt is useful.\nVerb form\nGood agreement.",
    ))
    assert result.count("### What you can improve") == 1
    assert result.count("### What you did well") == 1
    assert "Feedback: Good agreement." in result


def test_legacy_active_strengths_with_appended_corrections():
    raw = """Grammar
What you can improve1
What you did well1
You said
It is useful.
Verb form
Good agreement.
Homework
Read the notes.
What you can improve1
You said
This work.
Correction
This works.
Verb form
Use singular agreement.
"""
    result = format_insights(raw, "Example")
    grammar = result.split("## Grammar", 1)[1].split("## Homework", 1)[0]
    assert "### What you did well\n\n- You said: It is useful." in grammar
    assert "### What you can improve\n\n- You said: This work." in grammar
    assert "Correction: This works." in grammar
    assert "Read the notes." in result.split("## Homework", 1)[1]


def test_a_comma_date_beside_a_time_is_not_language_and_tutor():
    raw = "Example\nLesson Insights\nRecap\nGrammar\nVocabulary\nPronunciation\nHomework\nDecember 2, 2026\nDec 2, 10:00 – 10:50\nExample\nA useful recap.\n"
    result = format_insights(raw, "Example")
    assert "December 2, 2026" in result
    assert "Language:" not in result and "Tutor:" not in result
    assert "Lesson time: Dec 2, 10:00 – 10:50" in result


def test_unknown_number_after_speaking_totals_is_preserved():
    raw = "Speaking time\nYou\n8\n32 min (61%)\n21 min (39%)\n42\nA future numeric insight.\n"
    result = format_insights(raw, "Example")
    assert "42" in result
    assert "A future numeric insight." in result


def test_corrected_word_and_synonym_can_be_section_names():
    text = "Grammar\nYou said\nHomeworks\nCorrection\nHomework\nUse the uncountable noun."
    assert "Correction: Homework" in format_insights(text, "Example")
    text = "Vocabulary\nSynonyms\nYou said\nSchoolwork\nSynonym\nHomework"
    assert "Schoolwork → Homework" in format_insights(text, "Example")
