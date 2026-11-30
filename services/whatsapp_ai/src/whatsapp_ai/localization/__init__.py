"""Customer-facing fixed text in every language (FR-03, FR-07, FR-23).

- customer_copy.py / customer_copy.yaml: the reviewed text of the prewritten languages and
  the lookups the rest of the service uses (localized, weekday_name).
- copy_translator.py: machine translation of the English text into any other language.
- fixed_text_translations.py: when to translate, how long a turn waits, and saving
  translations so every replica reuses them.

Reading the customer's text (language detection, normalization, dates) lives in
whatsapp_ai/language/.
"""
