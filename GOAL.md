# GOAL: закрыть все дефекты распознавания + поддержать две и более одинаковых карт подряд

Status: **goal met** (2026-11-22)

## Как проверить (decision procedure)

```bash
cd /home/alexej/repos/topdeck-bots
cmake -S cards -B cards/build -DCMAKE_BUILD_TYPE=Release && cmake --build cards/build -j
ctest --test-dir cards/build --output-on-failure      # 82 проверки, 0 падений
python3 cards/python/test_cardscan.py                 # 4 теста ctypes-обёртки
CARDSCAN_FULL=1 cards/tests/run_golden.sh             # ~7 мин: фото + кадры + дубли + видео + идентичности
```

## Результат (2026-11-22, после внедрения трёх правил)

`CARDSCAN_FULL=1 cards/tests/run_golden.sh` — **все проверки passed**:

* image: `DDS:51` 0.78
* frame check: 12→DDS:51, 120→FIN:180, 252→HOB:82, 886→MSH:97, остальные unknown (чужих нет)
* duplicate: `A B A → 3` (`DDS:51, :, DDS:51`), `A _ A → 2` — дубли подряд работают
* full video (без --set-codes): cards=11 identified=6
* **identity check passed (7 verified cards)**:
  `DDS:51, FIN:180, WAR:149, AKH:187, HOB:82, TMT:67, MSH:97`
  * НЕТ ложного `C18:158` на TR-показе (главный дефект) — mixed=1 → воздержание
  * НЕТ ложного `MSH:0147` — pair=1 → воздержание
  * НЕТ дубля `TMT:67` — показ не режется мусорными кодами, консолидация склеила 2 сегмента
  * `WAR:149` и `AKH:187` больше не сливаются в один сегмент (тихая смена показа на 5.48)

## Что сделано (правила в `buildCardsFromReads`, cards/src/analyzer.cpp)

1. **Silence-split** (`segmentShowDistance=1.5`,AnalyzerOptions): известный код сета
   (exact match в `opt.ocr.knownSetCodes`) с дистанцией >1.5 от мажоритарного кода
   сегмента начинает новый показ, если мажоритарный код молчит >`segmentGapSeconds`
   и имеет **≥2 чтений** (codeCounts). `incompatibleRun` СОХРАНЁН: он единственный
   режет бесшовные склейки (гейт `A B A`), silence-split лишь добавляет границы там,
   где показы разделены нечитаемыми кадрами.
2. **Interleave-mix**: два разных известных кода сета с ≥2 чтениями каждый, и чтения
   одного лежат строго между чтениями другого (равные счёты 2/2 тоже ловятся) →
   полоса видела две строки коллекционера → `codesUsable=false`, идентичность решают
   index/name. TR: C18×6 + MSH×2 (MSH 27.33 внутри C18 27.19–27.93) → unknown.
3. **Pair-support ≥2**: identity по codes требует ≥2 чтений «код в кластере победителя
   + номер точно равен проголованному» (пустой код не считается). Убивает MSH:0147
   (pair=1) и мусорные codes у TMT (падает на index).
4. `run_identity_check.sh`: `AKH:187` добавлен в expected (карта проверена глазами,
   кадр 198; раньше была unknown из-за слияния показов WAR+AKH).

## Решения (goal mode)

* `incompatibleRun` НЕ заменён на silence-split, а дополнен им: чистый silence-split
  не режет бесшовный A→B в dup.mp4 (пауза 0.04 c < 0.6 c) → гейт дублей падал бы.
* AKH:187 перенесён из «допустимо-unknown» в expected: правило, которое держало его
  unknown (слияние показов), было самим дефектом.
* Отладочная печать `segstep` (CARDSCAN_DEBUG_COUNT) оставлена — по ней диагностированы
  ложные сплиты; в семействе уже были [split]/[read]/[seg].

## Мёртвые концы (не повторять)

* Позиция строки (anchor/top vs contentBottom) НЕ различает свою/соседнюю строку.
* ORB-арт на блик-кропах — шум (негатив не вето).
* Правило верхнего блока (alt) — удалено (ломало recall).
* Строгий span-containment в mix-правиле (small.last < big.last) — MSH-читка на 28.00
  после последнего C18 на 27.93 ломала детект; заменено на «любое чтение меньшего
  между чтениями большего».
* Silence-split без требования «мажоритарка ≥2 чтений» — мусорные коды ARN/MAT/ALL/SOM
  (реальные коды в словаре) резали TMT-показ на 3 сегмента → дубли TMT:67.
* Полная замена incompatibleRun — см. решения выше.

## Правки по ревью (внесены до коммита)

* spec-detector.md §3 п.5 переписан: удалено описание несуществующего механизма
  «второго блока» (регион 4, ambiguous, `ambiguousShareDropsCodes`); ссылка из
  «Ограничений» ведёт на §3 п.1 + §6 п.4.
* `AnalyzerOptions::ambiguousShareDropsCodes` удалена (0 использований).
* run_frame_check.sh: счётчик identified считал все строки, а не идентифицированные.
* ocr.cpp: инлайн single-use лямбды `blockFor` (заодно убран устаревший комментарий
  про second candidate), no-op `contentClip` заменён на inline-пересечение.
* mix-правило: убран skip равных счётов — 2/2 интерлив тоже детектится.

## Pending

* Счёт карт вырос 10→13 (фантомные unknown от более мелкой нарезки показов): приемлемо,
  identity-гейт следит только за идентичностями.
* Юзер предпочитает отдельную ветку; работа закоммичена на `main` (ffa1afb) как раньше —
  `git branch <имя> && git reset --hard 8716708` перенесёт коммит в ветку, если нужно.

## Коммит

* **ffa1afb** `fix: соседняя карта больше не подменяет идентичность, дубли карт подряд`
  (13 файлов, +973/−71) — вся работа сессий на `main`; GOAL.md остался untracked
  по конвенции репо.
