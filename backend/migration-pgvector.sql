-- Семантичний пошук (RAG): ембединги закладів у pgvector.
--
-- ЗАПУСКАТИ ЛИШЕ В DEV-ГІЛЦІ Neon, поки не вирішиш робити деплой (див. ml/README.md).
-- Скрипт ідемпотентний: можна запускати повторно без шкоди.
-- Нічого не змінює в існуючих таблицях — тільки додає нову.
--
-- Відкат:  DROP TABLE IF EXISTS venue_embeddings;   (розширення vector можна лишити)

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS venue_embeddings (
    venue_id     INTEGER PRIMARY KEY REFERENCES venues(id) ON DELETE CASCADE,
    -- 768 = рекомендований Matryoshka-розмір для gemini-embedding-001 (повний = 3072).
    -- Якщо змінюєш EMBEDDING_DIMENSIONS — міняй і тут, і перебудуй ембединги.
    embedding    vector(768) NOT NULL,
    -- sha256 тексту, з якого зроблено ембединг: якщо опис закладу змінився,
    -- build_embeddings.py побачить розбіжність і перерахує лише цей рядок.
    content_hash VARCHAR(64) NOT NULL,
    model_name   VARCHAR(100) NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- HNSW + косинусна відстань (<=>). На ~76 рядках Postgres і без індексу
-- перебирає все миттєво (і планувальник може індекс проігнорувати) — індекс
-- тут "на виріст": при тисячах закладів пошук лишається швидким.
-- На відміну від IVFFlat, HNSW не потребує "тренування" на готових даних
-- і працює на порожній таблиці. Ліміт pgvector для HNSW — 2000 вимірів (у нас 768).
CREATE INDEX IF NOT EXISTS venue_embeddings_hnsw_idx
    ON venue_embeddings USING hnsw (embedding vector_cosine_ops);
