"""SQL shared by the PostgreSQL and SQLite stores.

Statements use the `%(name)s` parameter style; the SQLite adapter translates it.
Timestamps are UTC epoch seconds so both databases compare them identically.
"""

# Migration 1 (migrations.py): the tables as they were before migrations existed. Never
# edit these statements; change the schema with a new migration instead. They keep IF NOT
# EXISTS so databases created before migrations existed adopt this one without error.
INITIAL_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS conversation_states (
        studio_id TEXT NOT NULL,
        channel TEXT NOT NULL,
        conversation_id TEXT NOT NULL,
        state_json TEXT NOT NULL,
        revision BIGINT NOT NULL,
        updated_at DOUBLE PRECISION NOT NULL,
        expires_at DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (studio_id, channel, conversation_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS conversation_states_expiry ON conversation_states (expires_at)",
    """
    CREATE TABLE IF NOT EXISTS message_claims (
        studio_id TEXT NOT NULL,
        channel TEXT NOT NULL,
        message_id TEXT NOT NULL,
        conversation_id TEXT NOT NULL,
        status TEXT NOT NULL,
        claim_token TEXT NOT NULL,
        lease_expires_at DOUBLE PRECISION NOT NULL,
        response_json TEXT,
        created_at DOUBLE PRECISION NOT NULL,
        expires_at DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (studio_id, channel, message_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS message_claims_expiry ON message_claims (expires_at)",
    """
    CREATE INDEX IF NOT EXISTS message_claims_conversation
        ON message_claims (studio_id, channel, conversation_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS conversation_leases (
        studio_id TEXT NOT NULL,
        channel TEXT NOT NULL,
        conversation_id TEXT NOT NULL,
        holder_id TEXT NOT NULL,
        expires_at DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (studio_id, channel, conversation_id)
    )
    """,
    # Fixed text machine-translated from English, one row per language and version of the
    # English text. No customer data; rows do not expire. A reviewer may correct
    # translation_json and set review_status to 'reviewed'.
    """
    CREATE TABLE IF NOT EXISTS fixed_text_translations (
        language TEXT NOT NULL,
        source_version TEXT NOT NULL,
        translation_json TEXT NOT NULL,
        review_status TEXT NOT NULL,
        created_at DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (language, source_version)
    )
    """,
    # Messages that called the LLM, per conversation, in the current minute or hour window
    # (window_name 'minute' or 'hour'). One row per window kind; a new window resets it.
    """
    CREATE TABLE IF NOT EXISTS conversation_llm_windows (
        studio_id TEXT NOT NULL,
        channel TEXT NOT NULL,
        conversation_id TEXT NOT NULL,
        window_name TEXT NOT NULL,
        window_start DOUBLE PRECISION NOT NULL,
        message_count BIGINT NOT NULL,
        expires_at DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (studio_id, channel, conversation_id, window_name)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS conversation_llm_windows_expiry
        ON conversation_llm_windows (expires_at)
    """,
    # Estimated LLM cost per studio and studio-local day, for the daily budget.
    """
    CREATE TABLE IF NOT EXISTS studio_llm_spend (
        studio_id TEXT NOT NULL,
        spend_day TEXT NOT NULL,
        cost_micro_usd BIGINT NOT NULL,
        expires_at DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (studio_id, spend_day)
    )
    """,
    "CREATE INDEX IF NOT EXISTS studio_llm_spend_expiry ON studio_llm_spend (expires_at)",
)

LOAD_CONVERSATION_LLM_WINDOWS = """
    SELECT window_name, message_count FROM conversation_llm_windows
    WHERE studio_id = %(studio_id)s AND channel = %(channel)s
      AND conversation_id = %(conversation_id)s
      AND ((window_name = 'minute' AND window_start = %(minute_start)s)
        OR (window_name = 'hour' AND window_start = %(hour_start)s)
        OR (window_name = 'day' AND window_start = %(day_start)s))
"""

# Counts up within the same window and starts again at 1 in a new one. Atomic, so
# replicas never lose a count.
COUNT_CONVERSATION_LLM_MESSAGE = """
    INSERT INTO conversation_llm_windows (studio_id, channel, conversation_id, window_name,
                                          window_start, message_count, expires_at)
    VALUES (%(studio_id)s, %(channel)s, %(conversation_id)s, %(window_name)s,
            %(window_start)s, 1, %(expires_at)s)
    ON CONFLICT (studio_id, channel, conversation_id, window_name) DO UPDATE
    SET message_count = CASE
            WHEN conversation_llm_windows.window_start = excluded.window_start
            THEN conversation_llm_windows.message_count + 1
            ELSE 1
        END,
        window_start = excluded.window_start,
        expires_at = excluded.expires_at
"""

LOAD_STUDIO_LLM_SPEND = """
    SELECT cost_micro_usd FROM studio_llm_spend
    WHERE studio_id = %(studio_id)s AND spend_day = %(spend_day)s
"""

ADD_STUDIO_LLM_SPEND = """
    INSERT INTO studio_llm_spend (studio_id, spend_day, cost_micro_usd, expires_at)
    VALUES (%(studio_id)s, %(spend_day)s, %(cost_micro_usd)s, %(expires_at)s)
    ON CONFLICT (studio_id, spend_day) DO UPDATE
    SET cost_micro_usd = studio_llm_spend.cost_micro_usd + excluded.cost_micro_usd
"""

LOAD_FIXED_TEXT_TRANSLATION = """
    SELECT translation_json, review_status FROM fixed_text_translations
    WHERE language = %(language)s AND source_version = %(source_version)s
"""

LIST_FIXED_TEXT_TRANSLATIONS = """
    SELECT language, review_status FROM fixed_text_translations
    WHERE source_version = %(source_version)s
    ORDER BY language
"""

# A person's reviewed wording replaces the machine translation for the same English text.
SAVE_REVIEWED_TRANSLATION = """
    INSERT INTO fixed_text_translations (language, source_version, translation_json,
                                         review_status, created_at)
    VALUES (%(language)s, %(source_version)s, %(translation_json)s, 'reviewed', %(now)s)
    ON CONFLICT (language, source_version)
    DO UPDATE SET translation_json = excluded.translation_json, review_status = 'reviewed'
"""

# The first replica to save wins; the others then load that row, so all use one wording.
SAVE_FIXED_TEXT_TRANSLATION = """
    INSERT INTO fixed_text_translations (language, source_version, translation_json,
                                         review_status, created_at)
    VALUES (%(language)s, %(source_version)s, %(translation_json)s, 'machine', %(now)s)
    ON CONFLICT (language, source_version) DO NOTHING
"""

# A claim can be taken over, in the same conversation, when it failed or its processing
# lease ran out (the previous worker died); in any conversation once its retention period
# has passed. A message_id still held by another conversation is never taken over.
CLAIM_MESSAGE = """
    INSERT INTO message_claims (studio_id, channel, message_id, conversation_id, status,
                                claim_token, lease_expires_at, response_json, created_at,
                                expires_at)
    VALUES (%(studio_id)s, %(channel)s, %(message_id)s, %(conversation_id)s, 'in_progress',
            %(claim_token)s, %(lease_expires_at)s, NULL, %(now)s, %(expires_at)s)
    ON CONFLICT (studio_id, channel, message_id) DO UPDATE
    SET conversation_id = excluded.conversation_id,
        status = 'in_progress',
        claim_token = excluded.claim_token,
        lease_expires_at = excluded.lease_expires_at,
        response_json = NULL,
        created_at = excluded.created_at,
        expires_at = excluded.expires_at
    WHERE (message_claims.conversation_id = excluded.conversation_id
           AND (message_claims.status = 'failed'
                OR (message_claims.status = 'in_progress'
                    AND message_claims.lease_expires_at <= %(now)s)))
       OR message_claims.expires_at <= %(now)s
    RETURNING claim_token
"""

READ_CLAIM = """
    SELECT status, response_json, conversation_id FROM message_claims
    WHERE studio_id = %(studio_id)s AND channel = %(channel)s AND message_id = %(message_id)s
"""

FAIL_CLAIM = """
    UPDATE message_claims SET status = 'failed'
    WHERE studio_id = %(studio_id)s AND channel = %(channel)s AND message_id = %(message_id)s
      AND claim_token = %(claim_token)s AND status = 'in_progress'
"""

COMPLETE_CLAIM = """
    UPDATE message_claims
    SET status = 'completed', response_json = %(response_json)s, lease_expires_at = %(now)s
    WHERE studio_id = %(studio_id)s AND channel = %(channel)s AND message_id = %(message_id)s
      AND claim_token = %(claim_token)s AND status = 'in_progress'
    RETURNING claim_token
"""

ACQUIRE_LEASE = """
    INSERT INTO conversation_leases (studio_id, channel, conversation_id, holder_id, expires_at)
    VALUES (%(studio_id)s, %(channel)s, %(conversation_id)s, %(holder_id)s, %(expires_at)s)
    ON CONFLICT (studio_id, channel, conversation_id) DO UPDATE
    SET holder_id = excluded.holder_id, expires_at = excluded.expires_at
    WHERE conversation_leases.expires_at <= %(now)s
    RETURNING holder_id
"""

RELEASE_LEASE = """
    DELETE FROM conversation_leases
    WHERE studio_id = %(studio_id)s AND channel = %(channel)s
      AND conversation_id = %(conversation_id)s AND holder_id = %(holder_id)s
"""

LOAD_STATE = """
    SELECT state_json, revision FROM conversation_states
    WHERE studio_id = %(studio_id)s AND channel = %(channel)s
      AND conversation_id = %(conversation_id)s AND expires_at > %(now)s
"""

# A first save may replace an expired row: that conversation is starting over.
INSERT_STATE = """
    INSERT INTO conversation_states (studio_id, channel, conversation_id, state_json, revision,
                                     updated_at, expires_at)
    VALUES (%(studio_id)s, %(channel)s, %(conversation_id)s, %(state_json)s, 1, %(now)s,
            %(expires_at)s)
    ON CONFLICT (studio_id, channel, conversation_id) DO UPDATE
    SET state_json = excluded.state_json, revision = conversation_states.revision + 1,
        updated_at = excluded.updated_at, expires_at = excluded.expires_at
    WHERE conversation_states.expires_at <= %(now)s
    RETURNING revision
"""

UPDATE_STATE = """
    UPDATE conversation_states
    SET state_json = %(state_json)s, revision = revision + 1, updated_at = %(now)s,
        expires_at = %(expires_at)s
    WHERE studio_id = %(studio_id)s AND channel = %(channel)s
      AND conversation_id = %(conversation_id)s AND revision = %(expected_revision)s
    RETURNING revision
"""

DELETE_CONVERSATION_STATEMENTS = (
    """
    DELETE FROM conversation_states
    WHERE studio_id = %(studio_id)s AND channel = %(channel)s
      AND conversation_id = %(conversation_id)s
    """,
    """
    DELETE FROM message_claims
    WHERE studio_id = %(studio_id)s AND channel = %(channel)s
      AND conversation_id = %(conversation_id)s
    """,
    """
    DELETE FROM conversation_leases
    WHERE studio_id = %(studio_id)s AND channel = %(channel)s
      AND conversation_id = %(conversation_id)s
    """,
    """
    DELETE FROM conversation_llm_windows
    WHERE studio_id = %(studio_id)s AND channel = %(channel)s
      AND conversation_id = %(conversation_id)s
    """,
)

DELETE_EXPIRED_STATES = (
    "DELETE FROM conversation_states WHERE expires_at <= %(now)s RETURNING studio_id"
)
# In-progress claims are kept until their processing lease has also ended.
DELETE_EXPIRED_CLAIMS = (
    "DELETE FROM message_claims WHERE expires_at <= %(now)s AND lease_expires_at <= %(now)s "
    "RETURNING studio_id"
)
DELETE_EXPIRED_LEASES = (
    "DELETE FROM conversation_leases WHERE expires_at <= %(now)s RETURNING studio_id"
)
DELETE_EXPIRED_USAGE_COUNTERS = (
    "DELETE FROM conversation_llm_windows WHERE expires_at <= %(now)s RETURNING studio_id",
    "DELETE FROM studio_llm_spend WHERE expires_at <= %(now)s RETURNING studio_id",
)
# Translations of older English text are never loaded again (the version is part of the
# key). Reviewed rows are kept: they hold a person's work.
DELETE_OUTDATED_TRANSLATIONS = """
    DELETE FROM fixed_text_translations
    WHERE source_version <> %(source_version)s AND review_status = 'machine'
      AND created_at < %(created_before)s
    RETURNING language
"""
