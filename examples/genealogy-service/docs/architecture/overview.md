# Архитектура

Platform принимает Document, Recognition выдаёт PersonMention, Genealogy выдаёт предложенную Relationship. Platform собирает ProcessingJob.
Все данные являются фиксированными тестовыми примерами; гипотезы не подтверждаются автоматически.
Контракты описывают данные входа и выхода, но не являются REST API. Будущая точка расширения — OpenAPI.
