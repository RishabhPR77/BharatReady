# Case study: what BharatReady found in Django

Planted bugs prove that a tool finds what its author thought of. So on 25 December 2026 BharatReady checked three widely used open-source projects that ship Hindi, Tamil and Bengali: the admin of **Django 5.2.20**, **Sphinx 9.1.1** and **Material for MkDocs 9.8.3**. They ran on a laptop, with only their own interface texts.

## The most serious find

Django's admin has a switch that makes someone a superuser. Its help text says:

> Designates that this user has all permissions without explicitly assigning them.

The Tamil translation says **the opposite**: இந்த பயனருக்கு எல்லா அங்கீகாரங்களும் வழங்கப்படவில்லை. Translated back by a separate model: *"Not all authorizations are given to this user."*

An administrator who trusts the Tamil text could give someone full control by mistake. The file was last changed in 2017, and the text was still there in Django's development version on the day of the check.

BharatReady flagged it with a plain rule, without any AI: the English says "without", and the Tamil has no word for it, only a verb that says "was not given". It marked it "Needs review", because the rule only sees that something is missing. It took a translation model to show how wrong the text is.

## Letters that lose their tops

![Choose all अनुमतियाँ, before and after](images/django-hindi.png)

In the Hindi admin, a button is exactly 16 pixels high and hides what sticks out. English fits. In अनुमतियाँ the curve of ि is shaved off, and ँ turns into another sign, ॅ.

BharatReady tried CSS changes in the open page and kept the first one that measurably worked. The repair is limited to Hindi:

```css
#id_permissions_add_all:lang(hi) { line-height: 1.6; height: auto }
```

It is not perfect. The button's icons share one picture, and the taller button shows a sliver of the next icon. Repairs are checked for hidden, lost and covered text, not for icons, so a person should still look. Django's development version no longer has the fixed height.

## Everything it reported

| Project | Page views | Not translated | Clipped letters | Meaning | Wrong reports | Missed English texts |
|---|---|---|---|---|---|---|
| Django admin | 100 | 168 | 6 | 2 | 0 | 0 |
| Sphinx | 16 | 21 | 0 | 0 | 0 | 0 |
| Material for MkDocs | 8 | 3 | 0 | 0 | 0 | 0 |

**Who decided what is right?** For 173 of the 200 reports, the project itself: the text is in its own list of texts to translate, and it was on the page in English. The other 27 were looked at one by one by an AI assistant, not by a native speaker. Some of them are written into a template, such as `alt="Search"` in Django, so no translator can reach them. That one was [reported to Django](https://code.djangoproject.com/ticket/37676) on 27 December 2026.

**What this does not prove:**

- Most reports are untranslated texts, which is the easiest kind to be sure about. Eight reports of other kinds are too few for a score.
- "Missed" counts only English left on the page. Nobody searched these projects for every clipped letter or wrong translation.
- Three projects made for developers are not a shop or a bank. Expect more false alarms on pages with many brand names.

## What it taught us

This work found four faults in BharatReady itself:

1. **Names of several words were ignored.** `--keep "Material for MkDocs"` had no effect.
2. **"Go" was missed.** Two-letter texts were skipped, because most are units such as km.
3. **`DEBUG=True` was called English text.** It is code.

4. **Correct Tamil and Bengali sentences were questioned.** Both languages often join "not" to the verb, as in முடியவில்லை or হয়নি, and the rule did not know these forms. Our own test sentences never used them. On 466 correct translations from GNOME, KDE and Ubuntu, the rule questioned 103. After the repair it questions 4.

All four are fixed and have tests. The table above is from after the fixes, so it is not a blind test.

## Run it yourself

```
uv run --with django==5.2.20 --with sphinx==9.1.1 --with mkdocs-material==9.8.3 python -m bharatready_evals.real
```

It takes about three minutes and lists every report that the projects' own files could not decide.
