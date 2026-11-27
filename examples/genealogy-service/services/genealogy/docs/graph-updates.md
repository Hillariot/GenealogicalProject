# C-04.3/C-04.4: обход и повторная оценка

## Обход

```python
from genealogy_matching.graph import GraphTraversal, TraversalOptions, TraversalLimits

index = GraphTraversal(snapshot, TraversalOptions(mode="component"))
page = index.walk(center_key, limits=TraversalLimits(max_nodes=100, max_edges=500))
while page.continuation is not None:
    # nodes/edges — очередные дельты; сохраняйте результаты прошлых страниц.
    page = index.walk(
        center_key,
        continuation=page.continuation,
        limits=TraversalLimits(max_nodes=100, max_edges=500),
    )
```

Центр — существующий GraphNode.key (person/group/mention), не ФИО. Ancestors идёт
против parent/adoptive_parent, descendants — по направлению, spouses — только через
супругов; through_spouses добавляет супружеские переходы к направленному режиму.
Neighbors возвращает непосредственные связи центра, component — связанный граф.
Siblings входят в component/neighbors; дополнительные факты не выводятся.

Индекс строится один раз по активной проекции: O(V+E), затем BFS использует deque,
отсортированные списки смежности и visited. Нет рекурсии. Можно явно включить weak,
stale или audit; политика публикации остаётся политикой C-04.1/2.

TraversalLimits задаёт максимальные узлы/рёбра **на страницу**, число adjacency
переходов max_neighbors, число операций max_steps, cooperative time budget.
TraversalOptions.max_depth — предел всего обхода от центра. По достижении бюджета
возвращаются truncated, точная причина, неполнота, examined_edges (рассмотренные
adjacency-записи, включая обратные), processed_nodes (полностью обработанные очереди
узлов), total_nodes/total_edges (накопленные уникальные результаты) и continuation.
Подготовка индекса измеряется отдельно и не входит в per-page time budget.
Depth cap — терминальное усечение, для большей глубины начните новый запрос.

Continuation сериализуется в JSON через Pydantic, привязан к snapshot_id,
центру и hash options. После смены снимка/режима/глубины отвергается. Размеры страниц
можно менять. Уже выданные узлы/рёбра повторно не возвращаются; ребро следующей
страницы может ссылаться на узел предыдущей. Это состояние доверенного вызывающего
кода, а не аутентифицированный публичный HTTP cursor: Backend должен проверять
доступ и защищать state от подмены. Повтор намеренно того же cursor возвращает ту
же страницу; для прогресса передавайте новый continuation. Бюджет, не позволяющий
ни одной операции, нужно увеличить. Полный обход достаточной глубины/бюджета
возвращает все существующие рёбра выбранного режима.

## Планирование и вызов C-02

```python
from genealogy_matching.graph import plan_update, reassess

plan = plan_update(old_graph, latest_input, expected_snapshot_id=old_graph.snapshot_id)
# Получите у авторизованного reader актуальные полные C-02 контексты этих документов.
contexts = provider.relationship_contexts(plan.document_ids)
update = reassess(old_graph, latest_input, contexts, plan=plan)
# Backend сохраняет update.previous / update.snapshot / update.inference_results.
```

latest_input — полная текущая GraphInput-проекция рассматриваемого набора; это не
произвольный patch. Полные данные старого графа доступны в previous. План обнаруживает
изменения inputs/text SHA, extraction, structured Mention/Fact revisions/values,
identity decisions, ConfirmedIdentity и эффективных reviewed/manual relationships.
Используются реальные Fact.depends_on_ids, C-02 proposal/factor dependency_ids,
evidence/input IDs, context fingerprints и manifest из сохранённых доказательств.
Метаданные страниц сравниваются по существующему dataset SHA; отдельной версии БД нет.

План включает транзитивно зависимые отношения. Новое подтверждение/отклонение
родителя/супруга или C-01 identity может соединить/разделить семейные ветви:
индексированный обход расширяет область по старым/новым endpoint-связям и группам,
объясняя FAMILY_SCOPE_EXPANDED. Отдельная несвязанная ветвь не анализируется. Изменение
одного источника анализирует его контекст и необходимые зависимости, не весь архив.
UpdateLimits ограничивает документы и отношения; превышение блокирует применение,
а не выдаёт частичный результат за полный.

C-02 контексты должны содержать **все** текущие inputs/mentions/facts выбранных страниц.
Старые версии, неполные/выходящие за план контексты и stale source input отвергаются.
Настоящие ConfirmedKinship передаются авторизованным reader, не фабрикуются из ID
автора. Требуется точное соответствие текущим effective confirmed relationships.
Устаревшие подтверждённые доказательства нельзя подавать как актуальный inference
input. Для нескольких страниц reader может использовать существующий Backend-подход:
объединённый MatchingDataset без одиночной extraction/source metadata и проверенные
нейтральные refs контекста; выходные refs адаптер C-04 восстанавливает из каждой
исходной страницы с её extraction SHA, архивными сведениями и URL.

Reassess вызывает именно infer_relationships C-02. Truncated C-02 output не применяется.
При отсутствии context возвращается применимое описание reanalyze_scope для вызывающего
кода; никакой настоящий Worker/очередь здесь не подключён. Review status и семантика
существующих confirmed/rejected/manual не заменяются automatic output. Новые предложения
такой же пары/типа/события сохраняются отдельно в automatic_candidates/inference_results,
а не автоматически переутверждают reviewed relation. Старые proposed сохраняются stale;
обновлённые hypotheses добавляются как новые локальные вычисленные ревизии local-c02:sha,
не выдаваемые за Backend RelationRevision ID. Неизменённые reviewed assertions, связанные
с изменившимся source-контекстом, становятся stale отдельно от confirmed/rejected status,
даже если исправление structured и OCR version ID остался прежним.

## Идемпотентность и история

GraphSnapshot получает необязательные previous_snapshot_id/update_basis; GraphUpdate
хранит полный previous, новый снимок, план, node/edge diff, реальные C-02 результаты и
новые кандидаты. Исторические данные не удаляются. Это сериализуемые данные для
хранилища вызывающего Backend, а не таблицы/сохранённый журнал.

Update basis включает существующие dataset fingerprints, C-01 и human/manual decisions,
C-02 config. Генерируемые proposed и source_revision индекса исключены из триггера:
повтор одинакового входа — no-op. Изменённая C-02 конфигурация переоценивает исходный
набор; повтор новой конфигурации снова no-op. Перед применением план перепроверяется
по previous snapshot ID и target fingerprint, устаревший план отклоняется.

## Измерения

Из корня репозитория (venv, текущий genealogy/src в PYTHONPATH):

```text
python examples/genealogy-service/services/genealogy/benchmarks/graph_scale.py
```

Выход: benchmarks/c044-graph.json. Входные фабрики общие с регрессионными тестами,
поэтому требуется dev pytest. Раздельно измеряются preparation, build, index,
full/bounded walk, plan, context preparation и reanalysis с новым snapshot. Memory —
дополнительные Python allocations через tracemalloc, не полный RSS. Каждый набор
1000 узлов связан; complex содержит цикл, усыновление и несколько/повторные браки.
Это synthetic measurements с включённым tracemalloc, не production SLA.
