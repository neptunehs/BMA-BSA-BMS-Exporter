using System;
using System.Globalization;

namespace AtomEditor.App;

/// <summary>
/// Runtime-switchable UI strings, mirroring the zh/en/ru convention of the existing
/// gui/*/i18n.py tools.
///
/// Note for net48: there is no Application.Current.Resources, so switching language
/// walks the open form and re-applies every label via <see cref="ILocalizable"/>.
/// Diagnostic spec citations are NEVER translated.
/// </summary>
internal static class Loc
{
    internal static readonly string[] Languages = { "zh", "en", "ru" };

    internal static readonly string[] LanguageNames = { "中文", "English", "Русский" };

    private static readonly System.Collections.Generic.Dictionary<string, string[]> Table =
        new System.Collections.Generic.Dictionary<string, string[]>
    {
        { "app.title",     new[] { "Atom 编辑器", "Atom Editor", "Редактор Atom" } },
        { "btn.open",      new[] { "打开(&O)", "Open(&O)", "Открыть(&O)" } },
        { "btn.save",      new[] { "保存(&S)", "Save(&S)", "Сохранить(&S)" } },
        { "btn.saveas",    new[] { "另存为(&A)", "Save As(&A)", "Сохранить как(&A)" } },
        { "btn.reload",    new[] { "重新载入(&R)", "Reload(&R)", "Перезагрузить(&R)" } },
        { "btn.validate",  new[] { "校验(&V)", "Validate(&V)", "Проверить(&V)" } },
        { "btn.vocab",     new[] { "词表(&B)", "Vocabulary(&B)", "Словарь(&B)" } },
        { "btn.bsa",       new[] { "动画片段(&C)", "Clips(&C)", "Клипы(&C)" } },
        { "btn.lang",      new[] { "语言", "Language", "Язык" } },
        { "btn.addKey",    new[] { "+ 键", "+ Key", "+ Ключ" } },
        { "btn.addBlock",  new[] { "+ 块", "+ Block", "+ Блок" } },
        { "btn.delBlock",  new[] { "删除此块", "Delete block", "Удалить блок" } },
        { "btn.cancel",    new[] { "取消", "Cancel", "Отмена" } },

        { "col.level",     new[] { "级别", "Level", "Уровень" } },
        { "col.rule",      new[] { "规则", "Rule", "Правило" } },
        { "col.where",     new[] { "位置", "Where", "Где" } },
        { "col.message",   new[] { "说明", "Message", "Сообщение" } },
        { "col.spec",      new[] { "规范", "Spec", "Спец" } },
        { "col.key",       new[] { "键", "Key", "Ключ" } },
        { "col.value",     new[] { "值", "Value", "Значение" } },
        { "col.frame",     new[] { "帧", "Frame", "Кадр" } },
        { "col.label",     new[] { "标签", "Label", "Метка" } },

        { "sev.error",     new[] { "错误", "Error", "Ошибка" } },
        { "sev.warning",   new[] { "警告", "Warning", "Предупреждение" } },
        { "sev.info",      new[] { "提示", "Info", "Инфо" } },

        { "status.noFile", new[] { "未打开文件", "No file open", "Файл не открыт" } },
        { "status.clean",  new[] { "无问题", "No problems", "Проблем нет" } },
        { "status.unsaved", new[] { "（未保存）", "(unsaved)", "(не сохранено)" } },

        { "misc.select",   new[] { "在左侧选择一个块", "Select a block on the left", "Выберите блок слева" } },
        { "misc.empty",    new[] { "（空块）", "(empty block)", "(пустой блок)" } },
        { "misc.notRead",  new[] { "游戏引擎从不读取此块——在此处的修改不会影响游戏。",
                                   "The game engine never reads this block — edits here have no effect in game.",
                                   "Игровой движок никогда не читает этот блок — правки не влияют на игру." } },
        { "misc.discard",  new[] { "放弃未保存的修改？", "Discard unsaved changes?", "Отменить несохранённые изменения?" } },
        { "misc.slotRange", new[] { "slot 必须在 0..8 之间。引擎会自动钳制，那样会静默丢弃你的意图。",
                                    "slot must be 0..8. The engine clamps, silently discarding your intent.",
                                    "slot должен быть 0..8. Движок обрежет, молча потеряв смысл." } },
        { "open.title",    new[] { "打开 atom 文件", "Open atom file", "Открыть atom-файл" } },
        { "save.title",    new[] { "保存 atom 文件", "Save atom file", "Сохранить atom-файл" } },
        { "err.open",      new[] { "打开失败", "Open failed", "Ошибка открытия" } },
        { "err.save",      new[] { "保存失败", "Save failed", "Ошибка сохранения" } },
        { "err.title",     new[] { "无法执行", "Cannot do that", "Невозможно" } },

        { "dlg.addKeyTitle",   new[] { "添加键值", "Add key", "Добавить ключ" } },
        { "dlg.addBlockTitle", new[] { "添加子块", "Add block", "Добавить блок" } },

        { "misc.structureHint", new[] { "新增的行会沿用本文件的缩进风格。",
                                        "New lines follow this file's own indentation.",
                                        "Новые строки используют отступы этого файла." } },
        { "hint.arenaBonus",    new[] { "arena_bonuses 必须从 1 连续编号；删除会自动重排。",
                                        "arena_bonuses must be numbered 1..N with no gap; " +
                                        "deleting renumbers the rest.",
                                        "arena_bonuses нумеруется 1..N без пропусков; " +
                                        "после удаления номера пересчитываются." } },

        { "ask.dupKey",   new[] { "这个块里已经有同名的键。仍然添加吗？",
                                  "This block already has that key. Add it anyway?",
                                  "В этом блоке уже есть такой ключ. Всё равно добавить?" } },
        { "ask.delKey",   new[] { "删除这一行？\n\n{0}",
                                  "Delete this line?\n\n{0}",
                                  "Удалить эту строку?\n\n{0}" } },
        { "ask.delBonus", new[] { "删除 bonus #{0}？\n\n剩下的会自动重排为 1..N。",
                                  "Delete bonus #{0}?\n\nThe rest will be renumbered to 1..N.",
                                  "Удалить bonus #{0}?\n\nОстальные будут перенумерованы 1..N." } },

        { "err.noCloseBrace", new[] { "这个块找不到配对的 '}'，无法安全地插入。请先修复 D001 报告的括号问题。",
                                      "This block has no matching '}', so nothing can be inserted " +
                                      "safely. Fix the brace problems D001 reports first.",
                                      "У этого блока нет пары '}', вставка небезопасна. " +
                                      "Сначала исправьте скобки из D001." } },
        { "err.dupBlockName", new[] { "这个块里已经有一个同名的子块。",
                                      "This block already has a child with that name.",
                                      "В этом блоке уже есть подблок с таким именем." } },

        { "vocab.pick",    new[] { "选择包含 .lua / .lng 文件的文件夹（通常是 mod 目录）",
                                  "Choose a folder containing .lua / .lng files (usually a mod directory)",
                                  "Выберите папку с файлами .lua / .lng (обычно папка мода)" } },
        { "vocab.none",    new[] { "该文件夹里没有找到 .lua 或 .lng 文件。",
                                  "No .lua or .lng files were found in that folder.",
                                  "В этой папке нет файлов .lua или .lng." } },
        { "vocab.status",  new[] { "词表: {0} lua 函数 / {1} 本地化键",
                                  "Vocabulary: {0} lua fns / {1} loc keys",
                                  "Словарь: {0} lua-функций / {1} ключей" } },

        { "bsa.pick",      new[] { "选择游戏或 session 目录（用于按名称查找 .bsa）",
                                  "Choose the game or session folder (used to find .bsa files by name)",
                                  "Выберите папку игры или сессии (поиск .bsa по имени)" } },
        { "bsa.status",    new[] { "片段: {0} 个 bsa", "Clips: {0} bsa", "Клипы: {0} bsa" } },
        { "bsa.none",      new[] { "未设置片段目录（D002 静默）",
                                  "No clip folder set (D002 inactive)",
                                  "Папка клипов не задана (D002 неактивно)" } },

        { "err.unbalanced", new[] { "保存被拒绝：你的编辑让花括号不再配对（原有 {0} 个 '{{'，{1} 个 '}}'）。\n\n" +
                                     "文件未改动。请撤销刚才的结构改动。",
                                    "Save refused: your edits left the braces unbalanced " +
                                    "({0} '{{', {1} '}}').\n\nNothing was written. Undo the " +
                                    "structural change you just made.",
                                    "Сохранение отклонено: скобки не сбалансированы " +
                                    "({0} '{{', {1} '}}').\n\nФайл не изменён. Отмените последнее " +
                                    "структурное изменение." } },
    };

    internal static string Current { get; private set; } = DetectLanguage();

    /// <summary>Resolves a string id, falling back to English then to the id itself.</summary>
    internal static string T(string id)
    {
        string[] arr;
        if (!Table.TryGetValue(id, out arr)) return id;
        int i = Array.IndexOf(Languages, Current);
        if (i < 0) i = 1;
        return i < arr.Length ? arr[i] : (arr.Length > 1 ? arr[1] : arr[0]);
    }

    internal static void SetLanguage(string lang)
    {
        if (Array.IndexOf(Languages, lang) < 0) return;
        Current = lang;
    }

    /// <summary>System locale -> our language, matching i18n.py's prefix test.</summary>
    private static string DetectLanguage()
    {
        string raw;
        try { raw = CultureInfo.CurrentUICulture.Name; }
        catch { raw = ""; }

        if (raw.StartsWith("zh", StringComparison.OrdinalIgnoreCase)) return "zh";
        if (raw.StartsWith("ru", StringComparison.OrdinalIgnoreCase)) return "ru";
        return "en";
    }
}

/// <summary>A control whose text depends on the active language.</summary>
internal interface ILocalizable
{
    void ApplyLanguage();
}
