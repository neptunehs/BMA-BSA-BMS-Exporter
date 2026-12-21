"""Runtime-switchable UI strings -- port of ``App/Loc.cs``.

Mirrors the zh/en/ru convention of the other ``gui/*/i18n.py`` tools. 

Two rules the table encodes, both load-bearing:

* **Diagnostic spec citations are never translated.** A citation means the same thing in
  every language, and a translated citation would point at nothing.
* **Rule ids are never translated** (``D019`` is the rule's name, not a word).

The table is keyed exactly like the C# one, so a missing key is visible as the key
itself rather than as a silent blank -- ``T`` falls back to English and then to the id.
"""

import locale

LANGUAGES = ("zh", "en", "ru")
LANGUAGE_NAMES = ("中文", "English", "Русский")

#: id -> (zh, en, ru). Copied key-for-key from ``Loc.cs``.
TABLE = {
    "app.title": ("Atom 编辑器", "Atom Editor", "Редактор Atom"),
    "btn.open": ("打开(&O)", "Open(&O)", "Открыть(&O)"),
    "btn.save": ("保存(&S)", "Save(&S)", "Сохранить(&S)"),
    "btn.saveas": ("另存为(&A)", "Save As(&A)", "Сохранить как(&A)"),
    "btn.reload": ("重新载入(&R)", "Reload(&R)", "Перезагрузить(&R)"),
    "btn.validate": ("校验(&V)", "Validate(&V)", "Проверить(&V)"),
    "btn.vocab": ("词表(&B)", "Vocabulary(&B)", "Словарь(&B)"),
    "btn.bsa": ("动画片段(&C)", "Clips(&C)", "Клипы(&C)"),
    "btn.lang": ("语言", "Language", "Язык"),
    "btn.addKey": ("+ 键", "+ Key", "+ Ключ"),
    "btn.addBlock": ("+ 块", "+ Block", "+ Блок"),
    "btn.delBlock": ("删除此块", "Delete block", "Удалить блок"),
    "btn.cancel": ("取消", "Cancel", "Отмена"),

    "col.level": ("级别", "Level", "Уровень"),
    "col.rule": ("规则", "Rule", "Правило"),
    "col.where": ("位置", "Where", "Где"),
    "col.message": ("说明", "Message", "Сообщение"),
    "col.key": ("键", "Key", "Ключ"),
    "col.value": ("值", "Value", "Значение"),
    "col.frame": ("帧", "Frame", "Кадр"),
    "col.label": ("标签", "Label", "Метка"),

    "sev.error": ("错误", "Error", "Ошибка"),
    "sev.warning": ("警告", "Warning", "Предупреждение"),
    "sev.info": ("提示", "Info", "Инфо"),

    "status.noFile": ("未打开文件", "No file open", "Файл не открыт"),
    "status.clean": ("无问题", "No problems", "Проблем нет"),
    "status.unsaved": ("（未保存）", "(unsaved)", "(не сохранено)"),

    "misc.select": ("在左侧选择一个块", "Select a block on the left",
                    "Выберите блок слева"),
    "misc.empty": ("（空块）", "(empty block)", "(пустой блок)"),
    "misc.notRead": ("游戏引擎从不读取此块——在此处的修改不会影响游戏。",
                     "The game engine never reads this block — edits here have no "
                     "effect in game.",
                     "Игровой движок никогда не читает этот блок — правки не влияют "
                     "на игру."),
    "misc.discard": ("放弃未保存的修改？", "Discard unsaved changes?",
                     "Отменить несохранённые изменения?"),
    "misc.slotRange": ("slot 必须在 0..8 之间。引擎会自动钳制，那样会静默丢弃你的意图。",
                       "slot must be 0..8. The engine clamps, silently "
                       "discarding your intent.",
                       "slot должен быть 0..8. Движок обрежет, молча потеряв смысл."),
    "open.title": ("打开 atom 文件", "Open atom file", "Открыть atom-файл"),
    "save.title": ("保存 atom 文件", "Save atom file", "Сохранить atom-файл"),
    "err.open": ("打开失败", "Open failed", "Ошибка открытия"),
    "err.save": ("保存失败", "Save failed", "Ошибка сохранения"),
    "err.title": ("无法执行", "Cannot do that", "Невозможно"),

    "dlg.addKeyTitle": ("添加键值", "Add key", "Добавить ключ"),
    "dlg.addBlockTitle": ("添加子块", "Add block", "Добавить блок"),

    "misc.structureHint": ("新增的行会沿用本文件的缩进风格。",
                           "New lines follow this file's own indentation.",
                           "Новые строки используют отступы этого файла."),
    "hint.arenaBonus": ("arena_bonuses 必须从 1 连续编号；删除会自动重排。",
                        "arena_bonuses must be numbered 1..N with no gap; "
                        "deleting renumbers the rest.",
                        "arena_bonuses нумеруется 1..N без пропусков; "
                        "после удаления номера пересчитываются."),

    "ask.dupKey": ("这个块里已经有同名的键。仍然添加吗？",
                   "This block already has that key. Add it anyway?",
                   "В этом блоке уже есть такой ключ. Всё равно добавить?"),
    "ask.delKey": ("删除这一行？\n\n{0}", "Delete this line?\n\n{0}",
                   "Удалить эту строку?\n\n{0}"),
    "ask.delBonus": ("删除 bonus #{0}？\n\n剩下的会自动重排为 1..N。",
                     "Delete bonus #{0}?\n\nThe rest will be renumbered to 1..N .",
                     "Удалить bonus #{0}?\n\nОстальные будут перенумерованы 1..N ."),
    "ask.delBlock": ("删除块 {0}？它里面的内容会一起删除。",
                     "Delete block {0}? Everything inside it goes too.",
                     "Удалить блок {0}? Всё содержимое тоже будет удалено."),
    "err.cannotDeleteMain": ("main 是单位的根块：删掉它，文件就不再是一个有效 atom，而且没有规则会提醒你（D003 只在 main 还存在时检查）。",
                             "main is the unit's root block: without it the file is no longer a "
                             "valid atom, and nothing would warn you (D003 only checks an "
                             "existing main).",
                             "main — корневой блок юнита: без него файл перестаёт быть "
                             "корректным atom, и ни одна проверка не предупредит (D003 "
                             "смотрит только существующий main)."),

    "col.clip": ("动画名字", "Clip name", "Имя клипа"),
    "col.params": ("参数", "Parameters", "Параметры"),
    "misc.animHint": ("名字留空 = 整段都是参数（/t: /fwd: /mo 这类链式写法）。",
                      "An empty name means the whole value is parameters (the /t: /fwd: /mo "
                      "chain forms).",
                      "Пустое имя означает, что всё значение — параметры (цепочки /t:, "
                      "/fwd:, /mo)."),
    "btn.fillNames": ("补齐动画名", "Fill clip names", "Дополнить имена"),
    "ask.fillNames": ("为 {0} 个动画填入 <atom>_<角色>.bsa？\n\n{1}\n\n"
                      "（这是命名建议，不是格式规定，写入前先看列表。）",
                      "Fill <atom>_<role>.bsa into {0} animation row(s)?\n\n{1}\n\n"
                      "(A naming default, not a format rule — check the list first.)",
                      "Заполнить <atom>_<role>.bsa в {0} строк(ах)?\n\n{1}\n\n"
                      "(Это именование по умолчанию, а не правило формата.)"),
    "misc.fillNamesNone": ("没有可补的行：空名字的行要么在参数里引用了别的 clip，要么用的是 /mo。",
                           "Nothing to fill: every row with an empty name either references "
                           "another clip or uses /mo.",
                           "Нечего заполнять: все строки с пустым именем ссылаются на другой "
                           "клип или используют /mo."),

    "err.noCloseBrace": ("这个块找不到配对的 '}'，无法安全地插入。请先修复 D001 报告的括号问题。",
                         "This block has no matching '}', so nothing can be inserted "
                         "safely. Fix the brace problems D001 reports first.",
                         "У этого блока нет пары '}', вставка небезопасна. "
                         "Сначала исправьте скобки из D001."),
    "err.dupBlockName": ("这个块里已经有同名的子块；引擎按名字只取第一个，后加的那个读不到。",
                         "This block already has a child with that name, and the engine "
                         "reads only the first one with a given name.",
                         "В этом блоке уже есть подблок с таким именем, а движок читает "
                         "только первый из них."),

    "vocab.pick": ("选择包含 .lua / .lng 文件的文件夹（通常是 mod 目录）",
                   "Choose a folder containing .lua / .lng files (usually a mod "
                   "directory)",
                   "Выберите папку с файлами .lua / .lng (обычно папка мода)"),
    "vocab.none": ("该文件夹里没有找到 .lua 或 .lng 文件。",
                   "No .lua or .lng files were found in that folder.",
                   "В этой папке нет файлов .lua или .lng."),
    "vocab.status": ("词表: {0} lua 函数 / {1} 本地化键",
                     "Vocabulary: {0} lua fns / {1} loc keys",
                     "Словарь: {0} lua-функций / {1} ключей"),

    "bsa.pick": ("选择游戏或 session 目录（用于按名称查找 .bsa）",
                 "Choose the game or session folder (used to find .bsa files by name)",
                 "Выберите папку игры или сессии (поиск .bsa по имени)"),
    "bsa.status": ("片段: {0} 个 bsa", "Clips: {0} bsa", "Клипы: {0} bsa"),
    "bsa.none": ("未设置片段目录（D002 静默）", "No clip folder set (D002 inactive)",
                 "Папка клипов не задана (D002 неактивно)"),

    "err.unbalanced": ("保存被拒绝：你的编辑让花括号不再配对（原有 {0} 个 '{{'，{1} 个 '}}'）。\n\n"
                       "文件未改动。请撤销刚才的结构改动。",
                       "Save refused: your edits left the braces unbalanced "
                       "({0} '{{', {1} '}}').\n\nNothing was written. Undo the "
                       "structural change you just made.",
                       "Сохранение отклонено: скобки не сбалансированы "
                       "({0} '{{', {1} '}}').\n\nФайл не изменён. Отмените последнее "
                       "структурное изменение."),
}

_current = "en"


def detect_language():
    """System locale -> our language, matching ``Loc.DetectLanguage``.

    The prefix test (``zh_CN`` -> ``zh``) is deliberate: it matches what the other
    ``gui/*/i18n.py`` tools do, so the tools agree on a machine.
    """
    try:
        raw = locale.getdefaultlocale()[0] or ""
    except (ValueError, TypeError):
        raw = ""
    low = raw.lower()
    if low.startswith("zh"):
        return "zh"
    if low.startswith("ru"):
        return "ru"
    return "en"


def current_language():
    return _current


def set_language(lang):
    """Switch language. An unknown tag is ignored, not silently mapped."""
    global _current
    if lang in LANGUAGES:
        _current = lang


def t(id, *args):
    """Resolve a string id, falling back to English and then to the id itself."""
    row = TABLE.get(id)
    if row is None:
        return id
    try:
        i = LANGUAGES.index(_current)
    except ValueError:
        i = 1
    if i >= len(row):
        text = row[1] if len(row) > 1 else row[0]
    else:
        text = row[i]
    return text.format(*args) if args else text
