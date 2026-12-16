using System.Collections.Concurrent;
using System.Globalization;
using System.Text.Json;
using SabberStoneCore.Enchants;
using SabberStoneCore.Enums;
using SabberStoneCore.Model;
using SabberStoneCore.Model.Entities;
using SabberStoneCore.Tasks;

internal static class WildMetadataRegistry
{
    private sealed class WildNoOpTask : SimpleTask
    {
        public static readonly WildNoOpTask Instance = new();

        public override TaskState Process(in Game game, in Controller controller, in IEntity source,
            in IPlayable target, in TaskStack stack = null) => TaskState.COMPLETE;
    }

    public const string UnknownDeckCardId = "WILD_UNKNOWN_DECK";
    private static int _syntheticHeroPowerDbfSeq = 900_000_000;
    private static readonly Power NoOpPower = new() { PowerTask = WildNoOpTask.Instance };
    private static readonly object Sync = new();
    private static readonly ConcurrentDictionary<string, Card> ByCardId = new(StringComparer.Ordinal);
    private static readonly ConcurrentDictionary<int, Card> ByDbfId = new();
    private static readonly ConcurrentDictionary<string, Card> FallbackByCardId = new(StringComparer.Ordinal);
    private static readonly string[] DefaultOverlayCandidates =
    [
        "data/wild_cache/wild-metadata-overlay.json",
        "wild/wild-metadata-overlay.json",
        "exp/runs/wild/wild-metadata-overlay.json",
        "fasterstone/facts/wild-metadata-overlay.json"
    ];

    public static bool IsEnabled { get; private set; }
    public static int Count => ByCardId.Count;
    public static string LoadedPath { get; private set; }

    public static bool IsMetadataOnly(Card card) => card != null && card.Power?.PowerTask is WildNoOpTask;

    public static void Initialize(string overlayPath = null)
    {
        lock (Sync)
        {
            EnableHooksLocked();
            string resolved = ResolveOverlayPath(overlayPath);
            if (!string.IsNullOrEmpty(overlayPath) && resolved == null)
                throw new FileNotFoundException($"Wild metadata overlay file not found: {overlayPath}", overlayPath);
            if (resolved == null)
            {
                WildCardScripts.Apply(ByCardId, ByDbfId);
                return;
            }
            if (string.Equals(LoadedPath, resolved, StringComparison.OrdinalIgnoreCase) && ByCardId.Count > 0)
                return;
            LoadOverlayJsonLocked(File.ReadAllText(resolved), resolved);
        }
    }

    public static void LoadOverlayJson(string json, string sourceLabel = "<inline>")
    {
        if (string.IsNullOrWhiteSpace(json))
            throw new ArgumentException("Wild metadata overlay JSON is empty.", nameof(json));
        lock (Sync)
        {
            EnableHooksLocked();
            LoadOverlayJsonLocked(json, sourceLabel);
        }
    }

    public static void ResetForTest()
    {
        lock (Sync)
        {
            IsEnabled = false;
            LoadedPath = null;
            ByCardId.Clear();
            ByDbfId.Clear();
            FallbackByCardId.Clear();
            Cards.ExternalById = null;
            Cards.ExternalByAssetId = null;
        }
    }

    public static Card TryByCardId(string cardId)
    {
        if (!IsEnabled || string.IsNullOrEmpty(cardId)) return null;
        return ByCardId.TryGetValue(cardId, out var card) ? card : null;
    }

    public static Card TryByDbfId(int dbfId)
    {
        if (!IsEnabled || dbfId <= 0) return null;
        return ByDbfId.TryGetValue(dbfId, out var card) ? card : null;
    }

    public static Card GetOrCreateMetadataOnlyFromCard(Card source)
    {
        if (source == null) return null;
        if (source.Implemented || IsMetadataOnly(source)) return source;
        if (ByCardId.TryGetValue(source.Id, out var registered)) return registered;
        return FallbackByCardId.GetOrAdd(source.Id, _ =>
        {
            Card clone;
            if ((source.ChooseOne || source.Tags.ContainsKey(GameTag.CHOOSE_ONE)) && !HasValidChooseOneOptions(source))
            {
                var tags = new List<Tag>(source.Tags.Count + 2)
                {
                    new(GameTag.CARDNAME, source.Name ?? source.Id)
                };
                if (!string.IsNullOrEmpty(source.Text))
                    tags.Add(new Tag(GameTag.CARDTEXT, source.Text));
                foreach (var kv in source.Tags)
                {
                    if (kv.Key is not (GameTag.CHOOSE_ONE or GameTag.CARDNAME or GameTag.CARDTEXT))
                        tags.Add(new Tag(kv.Key, kv.Value));
                }
                var refTags = source.RefTags.Select(kv => new Tag(kv.Key, kv.Value)).ToArray();
                clone = new Card(source.Id, source.AssetId, tags.ToArray(),
                    new Dictionary<PlayReq, int>(source.PlayRequirements),
                    source.Entourage?.ToArray() ?? Array.Empty<string>(),
                    refTags, preserveText: true);
            }
            else
            {
                clone = source.Clone();
            }
            clone.Power = NoOpPower;
            clone.Implemented = false;
            if (clone.Type == CardType.HERO)
                EnsureHeroPowerBinding(clone);
            return clone;
        });
    }

    public static Card CreateFallbackMetadataOnly(string cardId, CardType fallbackType, int dbfId = 0)
    {
        string id = string.IsNullOrWhiteSpace(cardId) ? "WILD_UNKNOWN" : cardId.Trim();
        if (ByCardId.TryGetValue(id, out var registered)) return registered;
        string key = $"{id}:{(int)fallbackType}:{dbfId}";
        var created = FallbackByCardId.GetOrAdd(key, _ =>
        {
            var card = BuildCard(
                cardId: id,
                dbfId: dbfId,
                name: id,
                cardType: fallbackType,
                cost: fallbackType == CardType.HERO_POWER ? 2 : 0,
                attack: fallbackType is CardType.MINION or CardType.WEAPON ? 1 : 0,
                health: fallbackType is CardType.MINION or CardType.WEAPON or CardType.LOCATION ? 1 : 0,
                durability: fallbackType is CardType.WEAPON or CardType.LOCATION ? 1 : 0,
                armor: 0,
                primaryClass: CardClass.NEUTRAL,
                allClasses: [CardClass.NEUTRAL],
                cardSet: 0,
                rarity: Rarity.COMMON,
                collectible: true,
                races: [],
                spellSchool: 0,
                spellPower: 0,
                mechanics: [],
                playRequirements: new Dictionary<PlayReq, int>());
            if (card.Type == CardType.HERO)
                EnsureHeroPowerBinding(card);
            return card;
        });
        FallbackByCardId.TryAdd(id, created);
        return created;
    }

    private static void EnableHooksLocked()
    {
        IsEnabled = true;
        Cards.ExternalById = TryExternalCardById;
        Cards.ExternalByAssetId = TryExternalCardByDbfId;
    }

    private static Card TryExternalCardById(string cardId)
    {
        if (!IsEnabled || string.IsNullOrEmpty(cardId)) return null;
        if (ByCardId.TryGetValue(cardId, out var card)) return card;
        return FallbackByCardId.TryGetValue(cardId, out var fallback) ? fallback : null;
    }

    private static Card TryExternalCardByDbfId(int dbfId)
    {
        if (!IsEnabled || dbfId <= 0) return null;
        return ByDbfId.TryGetValue(dbfId, out var card) ? card : null;
    }

    private static string ResolveOverlayPath(string overlayPath)
    {
        if (!string.IsNullOrWhiteSpace(overlayPath))
        {
            string expanded = Environment.ExpandEnvironmentVariables(overlayPath.Trim());
            if (File.Exists(expanded)) return Path.GetFullPath(expanded);
            string baseRel = Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, expanded));
            if (File.Exists(baseRel)) return baseRel;
            return null;
        }
        foreach (string candidate in DefaultOverlayCandidates)
        {
            string full = Path.GetFullPath(candidate);
            if (File.Exists(full)) return full;
        }
        return null;
    }

    private static void LoadOverlayJsonLocked(string json, string sourceLabel)
    {
        using var doc = JsonDocument.Parse(json);
        JsonElement entries;
        if (doc.RootElement.ValueKind == JsonValueKind.Array)
        {
            entries = doc.RootElement;
        }
        else if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                 TryGetPropertyIgnoreCase(doc.RootElement, "cards", out var cardsProp) &&
                 cardsProp.ValueKind == JsonValueKind.Array)
        {
            entries = cardsProp;
        }
        else
        {
            throw new InvalidDataException($"Unsupported wild metadata overlay format in {sourceLabel}.");
        }

        ByCardId.Clear();
        ByDbfId.Clear();
        FallbackByCardId.Clear();

        foreach (var item in entries.EnumerateArray())
        {
            if (item.ValueKind != JsonValueKind.Object) continue;
            var card = ParseOverlayCard(item);
            if (card == null) continue;
            if (IsBuiltInImplemented(card.Id)) continue;
            ByCardId[card.Id] = card;
            if (card.AssetId > 0)
                ByDbfId.TryAdd(card.AssetId, card);
        }
        foreach (var card in ByCardId.Values)
        {
            if (card.Type == CardType.HERO)
                EnsureHeroPowerBinding(card);
        }
        WildCardScripts.Apply(ByCardId, ByDbfId);
        LoadedPath = sourceLabel;
    }

    private static bool IsBuiltInImplemented(string cardId) =>
        Cards.TryGetBuiltIn(cardId, out var card) && card.Implemented;

    private static Card TryBuiltInCard(string cardId) =>
        Cards.TryGetBuiltIn(cardId, out var card) ? card : null;

    private static bool HasValidChooseOneOptions(Card source)
    {
        if (source == null || (!source.ChooseOne && !source.Tags.ContainsKey(GameTag.CHOOSE_ONE)))
            return true;
        if (source.Id == "TRL_343")
        {
            return TryBuiltInCard("TRL_343at1") != null && TryBuiltInCard("TRL_343ct1") != null &&
                   TryBuiltInCard("TRL_343dt1") != null && TryBuiltInCard("TRL_343bt1") != null;
        }
        var (optA, optB) = source.Id switch
        {
            "CORE_AT_037" => ("AT_037a", "AT_037b"),
            "CORE_EX1_154" => ("EX1_154a", "EX1_154b"),
            "CORE_EX1_160" => ("EX1_160a", "EX1_160b"),
            "CORE_OG_047" => ("OG_047a", "OG_047b"),
            "CORE_ONY_018" => ("ONY_018t", "ONY_018t2"),
            "CORE_TSC_650" => ("TSC_650a", "TSC_650d"),
            "Core_LOE_115" => ("LOE_115a", "LOE_115b"),
            "EDR_525" => ("EDR_525A", "EDR_525B"),
            "EDR_570" => ("EDR_570A", "EDR_570B"),
            "EDR_872" => ("EDR_872A", "EDR_872B"),
            _ => (source.Id + "a", source.Id + "b")
        };
        return TryBuiltInCard(optA) != null && TryBuiltInCard(optB) != null;
    }

    private static bool IsHardcodedDkHeroPower(int assetId) => assetId is
        42982 or 43188 or 43183 or 43013 or 45397 or 43181 or 43182 or 42944 or 45585 or 47631 or 48145;

    private static int TryGetBasicHeroPowerDbfId(CardClass cardClass)
    {
        if (cardClass is not (CardClass.DRUID or CardClass.HUNTER or CardClass.MAGE or CardClass.PALADIN or
            CardClass.PRIEST or CardClass.ROGUE or CardClass.SHAMAN or CardClass.WARLOCK or CardClass.WARRIOR or
            CardClass.DEATHKNIGHT or CardClass.DEMONHUNTER))
            return 0;
        var baseHero = Cards.HeroCard(cardClass);
        int hpDbf = baseHero?[GameTag.HERO_POWER] ?? 0;
        if (hpDbf <= 0) return 0;
        var hpCard = Cards.FromAssetId(hpDbf);
        return hpCard != null && hpCard.Type == CardType.HERO_POWER ? hpDbf : 0;
    }

    private static int NextSyntheticHeroPowerDbfId()
    {
        while (true)
        {
            int candidate = Interlocked.Increment(ref _syntheticHeroPowerDbfSeq);
            if (!ByDbfId.ContainsKey(candidate) && Cards.FromAssetId(candidate) == null)
                return candidate;
        }
    }

    private static void EnsureHeroPowerBinding(Card heroCard)
    {
        if (heroCard == null || heroCard.Type != CardType.HERO) return;
        int hpDbfId = heroCard[GameTag.HERO_POWER];
        if (hpDbfId > 0)
        {
            if (IsHardcodedDkHeroPower(hpDbfId)) return;
            var existing = TryByDbfId(hpDbfId) ?? Cards.FromAssetId(hpDbfId);
            if (existing != null && existing.Type == CardType.HERO_POWER)
            {
                if (!existing.Implemented && !IsMetadataOnly(existing))
                    ByDbfId[hpDbfId] = GetOrCreateMetadataOnlyFromCard(existing);
                return;
            }
            if (existing == null)
            {
                var synth = BuildSyntheticHeroPower(heroCard, hpDbfId);
                ByDbfId.TryAdd(hpDbfId, synth);
                FallbackByCardId.TryAdd(synth.Id, synth);
                return;
            }
        }

        int basicHpDbf = TryGetBasicHeroPowerDbfId(heroCard.Class);
        if (basicHpDbf > 0)
        {
            heroCard.Tags[GameTag.HERO_POWER] = basicHpDbf;
            return;
        }

        int synthDbf = NextSyntheticHeroPowerDbfId();
        var fallbackSynth = BuildSyntheticHeroPower(heroCard, synthDbf);
        ByDbfId.TryAdd(synthDbf, fallbackSynth);
        FallbackByCardId.TryAdd(fallbackSynth.Id, fallbackSynth);
        heroCard.Tags[GameTag.HERO_POWER] = synthDbf;
    }

    private static Card BuildSyntheticHeroPower(Card heroCard, int hpDbfId) => BuildCard(
        cardId: $"{heroCard.Id}_hp_{hpDbfId}",
        dbfId: hpDbfId,
        name: $"{heroCard.Name ?? heroCard.Id} Hero Power",
        cardType: CardType.HERO_POWER,
        cost: 2,
        attack: 0,
        health: 0,
        durability: 0,
        armor: 0,
        primaryClass: heroCard.Class,
        allClasses: [heroCard.Class],
        cardSet: 0,
        rarity: Rarity.COMMON,
        collectible: false,
        races: [],
        spellSchool: 0,
        spellPower: 0,
        mechanics: [],
        playRequirements: new Dictionary<PlayReq, int>());

    private static Card ParseOverlayCard(JsonElement obj)
    {
        string cardId = GetString(obj, "cardId") ?? GetString(obj, "id");
        if (string.IsNullOrWhiteSpace(cardId)) return null;
        cardId = cardId.Trim();

        var tagsDict = ParseTagsDict(obj);
        int dbfId = GetInt(obj, "dbfId") ?? GetInt(obj, "dbf") ?? GetInt(obj, "assetId") ?? 0;
        string name = GetString(obj, "name") ?? GetString(obj, "name_zh") ?? cardId;
        var cardType = ParseCardType(obj);
        int cost = Math.Max(0, GetInt(obj, "cost") ?? GetTagInt(tagsDict, GameTag.COST) ?? 0);
        int attack = Math.Max(0, GetInt(obj, "attack") ?? GetInt(obj, "atk") ?? GetTagInt(tagsDict, GameTag.ATK) ?? 0);
        int health = Math.Max(0, GetInt(obj, "health") ?? GetTagInt(tagsDict, GameTag.HEALTH) ?? 0);
        int durability = Math.Max(0, GetInt(obj, "durability") ?? GetTagInt(tagsDict, GameTag.DURABILITY) ?? 0);
        int armor = Math.Max(0, GetInt(obj, "armor") ?? GetTagInt(tagsDict, GameTag.ARMOR) ?? 0);
        if (cardType is CardType.WEAPON or CardType.LOCATION)
        {
            if (durability <= 0 && health > 0) durability = health;
            if (health <= 0 && durability > 0) health = durability;
        }

        var classes = ParseClasses(obj);
        var primaryClass = classes.Count > 0 ? classes[0] : CardClass.NEUTRAL;
        int cardSet = ParseCardSet(obj);
        var rarity = ParseRarity(obj, tagsDict);
        bool collectible = GetBool(obj, "collectible") ?? true;
        var races = ParseRaces(obj);
        int spellSchool = ParseSpellSchool(obj);
        int spellPower = Math.Max(0, GetInt(obj, "spellPower") ?? GetInt(obj, "spellDamage")
            ?? GetTagInt(tagsDict, GameTag.SPELLPOWER) ?? 0);
        int heroPowerDbfId = Math.Max(0, GetInt(obj, "heroPowerDbfId") ?? GetInt(obj, "heroPower")
            ?? GetTagInt(tagsDict, GameTag.HERO_POWER) ?? 0);
        int multiClassGroup = Math.Max(0, GetInt(obj, "multiClassGroup")
            ?? GetTagInt(tagsDict, GameTag.MULTI_CLASS_GROUP) ?? 0);
        int multipleClasses = Math.Max(0, GetInt(obj, "multipleClasses")
            ?? GetTagInt(tagsDict, GameTag.MULTIPLE_CLASSES) ?? 0);
        int costBlood = Math.Max(0, GetInt(obj, "costBlood") ?? GetTagInt(tagsDict, GameTag.COST_BLOOD) ?? 0);
        int costFrost = Math.Max(0, GetInt(obj, "costFrost") ?? GetTagInt(tagsDict, GameTag.COST_FROST) ?? 0);
        int costUnholy = Math.Max(0, GetInt(obj, "costUnholy") ?? GetTagInt(tagsDict, GameTag.COST_UNHOLY) ?? 0);
        int affectedBySpellPower = Math.Max(0, GetTagInt(tagsDict, GameTag.AFFECTED_BY_SPELL_POWER) ?? 0);
        var mechanics = ParseMechanics(obj);
        var playReqs = ParsePlayRequirements(obj);

        return BuildCard(cardId, dbfId, name, cardType, cost, attack, health, durability, armor,
            primaryClass, classes, cardSet, rarity, collectible, races, spellSchool, spellPower,
            mechanics, playReqs, heroPowerDbfId, multiClassGroup, multipleClasses,
            costBlood, costFrost, costUnholy, affectedBySpellPower);
    }

    private static Card BuildCard(string cardId, int dbfId, string name, CardType cardType,
        int cost, int attack, int health, int durability, int armor,
        CardClass primaryClass, IReadOnlyList<CardClass> allClasses, int cardSet, Rarity rarity,
        bool collectible, IReadOnlyList<Race> races, int spellSchool, int spellPower,
        IReadOnlyList<string> mechanics, Dictionary<PlayReq, int> playRequirements,
        int heroPowerDbfId = 0, int multiClassGroup = 0, int multipleClasses = 0,
        int costBlood = 0, int costFrost = 0, int costUnholy = 0, int affectedBySpellPower = 0)
    {
        var tags = new List<Tag>(32)
        {
            new(GameTag.CARDNAME, name),
            new(GameTag.CARDTYPE, (int)cardType),
            new(GameTag.COST, cost),
            new(GameTag.CLASS, (int)primaryClass)
        };
        if (cardSet != 0) tags.Add(new Tag(GameTag.CARD_SET, cardSet));
        if (rarity != Rarity.INVALID) tags.Add(new Tag(GameTag.RARITY, (int)rarity));
        if (collectible) tags.Add(new Tag(GameTag.COLLECTIBLE, 1));
        if (attack > 0 || cardType is CardType.MINION or CardType.WEAPON) tags.Add(new Tag(GameTag.ATK, attack));
        if (health > 0 || cardType is CardType.MINION or CardType.HERO or CardType.LOCATION) tags.Add(new Tag(GameTag.HEALTH, health));
        if (durability > 0 || cardType is CardType.WEAPON or CardType.LOCATION) tags.Add(new Tag(GameTag.DURABILITY, durability));
        if (armor > 0) tags.Add(new Tag(GameTag.ARMOR, armor));
        if (spellSchool > 0) tags.Add(new Tag(GameTag.SPELL_SCHOOL, spellSchool));
        if (heroPowerDbfId > 0) tags.Add(new Tag(GameTag.HERO_POWER, heroPowerDbfId));
        if (multiClassGroup > 0) tags.Add(new Tag(GameTag.MULTI_CLASS_GROUP, multiClassGroup));
        if (costBlood > 0) tags.Add(new Tag(GameTag.COST_BLOOD, costBlood));
        if (costFrost > 0) tags.Add(new Tag(GameTag.COST_FROST, costFrost));
        if (costUnholy > 0) tags.Add(new Tag(GameTag.COST_UNHOLY, costUnholy));
        if (affectedBySpellPower > 0) tags.Add(new Tag(GameTag.AFFECTED_BY_SPELL_POWER, affectedBySpellPower));

        int multiMask = multipleClasses;
        if (multiMask == 0 && allClasses.Count > 1)
        {
            foreach (var cls in allClasses)
            {
                int bit = (int)cls;
                if (bit > 0 && bit <= 32) multiMask |= 1 << (bit - 1);
            }
        }
        if (multiMask != 0) tags.Add(new Tag(GameTag.MULTIPLE_CLASSES, multiMask));

        if (races.Count > 0)
        {
            tags.Add(new Tag(GameTag.CARDRACE, (int)races[0]));
            for (int i = 1; i < races.Count; i++)
            {
                var extraTag = Card.AdditionalRaceTags.FirstOrDefault(p => p.Value == races[i]).Key;
                if (extraTag != default)
                    tags.Add(new Tag(extraTag, 1));
            }
        }

        var addedTags = new HashSet<GameTag>(tags.Select(t => t.GameTag));
        void AddFlagTag(GameTag tag, int val = 1)
        {
            if (addedTags.Add(tag)) tags.Add(new Tag(tag, val));
        }

        if (spellPower > 0) AddFlagTag(GameTag.SPELLPOWER, spellPower);

        foreach (string rawMech in mechanics)
        {
            string mech = rawMech.Trim().ToUpperInvariant();
            switch (mech)
            {
                case "TAUNT": AddFlagTag(GameTag.TAUNT); break;
                case "RUSH": AddFlagTag(GameTag.RUSH); break;
                case "CHARGE": AddFlagTag(GameTag.CHARGE); break;
                case "DIVINE_SHIELD": AddFlagTag(GameTag.DIVINE_SHIELD); break;
                case "LIFESTEAL": AddFlagTag(GameTag.LIFESTEAL); break;
                case "POISONOUS": AddFlagTag(GameTag.POISONOUS); break;
                case "REBORN": AddFlagTag(GameTag.REBORN); break;
                case "WINDFURY": AddFlagTag(GameTag.WINDFURY); break;
                case "MEGA_WINDFURY": AddFlagTag(GameTag.MEGA_WINDFURY); break;
                case "STEALTH": AddFlagTag(GameTag.STEALTH); break;
                case "TRADEABLE": AddFlagTag(GameTag.TRADEABLE); break;
                case "ELUSIVE":
                case "CANT_BE_TARGETED_BY_SPELLS":
                    AddFlagTag(GameTag.CANT_BE_TARGETED_BY_SPELLS);
                    AddFlagTag(GameTag.CANT_BE_TARGETED_BY_HERO_POWERS);
                    break;
                case "CANT_BE_TARGETED_BY_HERO_POWERS":
                    AddFlagTag(GameTag.CANT_BE_TARGETED_BY_HERO_POWERS);
                    break;
                case "CANT_ATTACK": AddFlagTag(GameTag.CANT_ATTACK); break;
                case "BATTLECRY": AddFlagTag(GameTag.BATTLECRY); break;
                case "DEATHRATTLE": AddFlagTag(GameTag.DEATHRATTLE); break;
                case "COMBO": AddFlagTag(GameTag.COMBO); break;
                case "SECRET": AddFlagTag(GameTag.SECRET); break;
                case "QUEST": AddFlagTag(GameTag.QUEST); break;
                case "AURA": AddFlagTag(GameTag.AURA); break;
                case "FREEZE": AddFlagTag(GameTag.FREEZE); break;
                case "OUTCAST": AddFlagTag(GameTag.OUTCAST); break;
                case "SPELLPOWER":
                case "SPELL_DAMAGE":
                    AddFlagTag(GameTag.SPELLPOWER, Math.Max(1, spellPower));
                    break;
                case "AFFECTED_BY_SPELL_POWER": AddFlagTag(GameTag.AFFECTED_BY_SPELL_POWER); break;
                case "FORGE": AddFlagTag((GameTag)2785); break;
                case "TITAN": AddFlagTag((GameTag)2772); break;
            }
        }

        var card = new Card(cardId, dbfId, tags.ToArray(), playRequirements,
            Array.Empty<string>(), Array.Empty<Tag>(), preserveText: true);
        card.Power = NoOpPower;
        card.Implemented = false;
        return card;
    }

    private static CardType ParseCardType(JsonElement obj)
    {
        if (TryGetPropertyIgnoreCase(obj, "cardType", out var prop) || TryGetPropertyIgnoreCase(obj, "type", out prop))
        {
            if (prop.ValueKind == JsonValueKind.Number && prop.TryGetInt32(out int num) &&
                Enum.IsDefined(typeof(CardType), num))
                return (CardType)num;
            if (prop.ValueKind == JsonValueKind.String)
            {
                string raw = prop.GetString()?.Trim().ToUpperInvariant();
                if (Enum.TryParse<CardType>(raw, ignoreCase: true, out var parsed)) return parsed;
            }
        }
        return CardType.MINION;
    }

    private static List<CardClass> ParseClasses(JsonElement obj)
    {
        var result = new List<CardClass>();
        if (TryGetPropertyIgnoreCase(obj, "classes", out var arr) && arr.ValueKind == JsonValueKind.Array)
        {
            foreach (var elem in arr.EnumerateArray())
            {
                var cls = ParseOneClass(elem);
                if (cls != CardClass.INVALID && !result.Contains(cls)) result.Add(cls);
            }
        }
        if (result.Count == 0 && TryGetPropertyIgnoreCase(obj, "cardClass", out var single))
        {
            var cls = ParseOneClass(single);
            if (cls != CardClass.INVALID) result.Add(cls);
        }
        if (result.Count == 0) result.Add(CardClass.NEUTRAL);
        return result;

        static CardClass ParseOneClass(JsonElement elem)
        {
            if (elem.ValueKind == JsonValueKind.Number && elem.TryGetInt32(out int num) &&
                Enum.IsDefined(typeof(CardClass), num))
                return (CardClass)num;
            if (elem.ValueKind == JsonValueKind.String &&
                Enum.TryParse<CardClass>(elem.GetString()?.Trim(), ignoreCase: true, out var parsed))
                return parsed;
            return CardClass.INVALID;
        }
    }

    private static int ParseCardSet(JsonElement obj)
    {
        if (!TryGetPropertyIgnoreCase(obj, "cardSet", out var prop)) return 0;
        if (prop.ValueKind == JsonValueKind.Number && prop.TryGetInt32(out int num)) return num;
        if (prop.ValueKind == JsonValueKind.String &&
            Enum.TryParse<CardSet>(prop.GetString()?.Trim(), ignoreCase: true, out var parsed))
            return (int)parsed;
        return 0;
    }

    private static Rarity ParseRarity(JsonElement obj, Dictionary<int, int> tagsDict)
    {
        if (TryGetPropertyIgnoreCase(obj, "rarity", out var prop))
        {
            if (prop.ValueKind == JsonValueKind.Number && prop.TryGetInt32(out int num) &&
                Enum.IsDefined(typeof(Rarity), num))
                return (Rarity)num;
            if (prop.ValueKind == JsonValueKind.String &&
                Enum.TryParse<Rarity>(prop.GetString()?.Trim(), ignoreCase: true, out var parsed))
                return parsed;
        }
        if (tagsDict != null && tagsDict.TryGetValue((int)GameTag.RARITY, out int tagNum) &&
            Enum.IsDefined(typeof(Rarity), tagNum))
            return (Rarity)tagNum;
        return Rarity.INVALID;
    }

    private static Dictionary<int, int> ParseTagsDict(JsonElement obj)
    {
        var result = new Dictionary<int, int>();
        if (!TryGetPropertyIgnoreCase(obj, "tags", out var prop)) return result;
        if (prop.ValueKind == JsonValueKind.Object)
        {
            foreach (var kv in prop.EnumerateObject())
            {
                if (TryParseTagKey(kv.Name, out int tagId) && TryParseTagVal(kv.Value, out int val))
                    result[tagId] = val;
            }
        }
        else if (prop.ValueKind == JsonValueKind.Array)
        {
            foreach (var elem in prop.EnumerateArray())
            {
                if (elem.ValueKind == JsonValueKind.Array)
                {
                    if (elem.GetArrayLength() >= 2 && TryParseTagKeyElement(elem[0], out int tagId) &&
                        TryParseTagVal(elem[1], out int val))
                        result[tagId] = val;
                }
                else if (elem.ValueKind == JsonValueKind.Object)
                {
                    int? keyNum = GetInt(elem, "tag") ?? GetInt(elem, "id") ?? GetInt(elem, "key");
                    string keyName = GetString(elem, "tag") ?? GetString(elem, "name") ?? GetString(elem, "key");
                    int? val = GetInt(elem, "value") ?? GetInt(elem, "val");
                    if (val.HasValue)
                    {
                        if (keyNum.HasValue) result[keyNum.Value] = val.Value;
                        else if (TryParseTagKey(keyName, out int tagId)) result[tagId] = val.Value;
                    }
                }
            }
        }
        return result;

        static bool TryParseTagKeyElement(JsonElement elem, out int tagId)
        {
            if (elem.ValueKind == JsonValueKind.Number && elem.TryGetInt32(out tagId)) return true;
            if (elem.ValueKind == JsonValueKind.String) return TryParseTagKey(elem.GetString(), out tagId);
            tagId = 0;
            return false;
        }

        static bool TryParseTagKey(string raw, out int tagId)
        {
            tagId = 0;
            if (string.IsNullOrWhiteSpace(raw)) return false;
            string trimmed = raw.Trim();
            if (int.TryParse(trimmed, NumberStyles.Integer, CultureInfo.InvariantCulture, out tagId))
                return true;
            if (Enum.TryParse<GameTag>(trimmed, ignoreCase: true, out var gt))
            {
                tagId = (int)gt;
                return true;
            }
            return false;
        }

        static bool TryParseTagVal(JsonElement elem, out int val)
        {
            if (elem.ValueKind == JsonValueKind.Number && elem.TryGetInt32(out val)) return true;
            if (elem.ValueKind == JsonValueKind.True) { val = 1; return true; }
            if (elem.ValueKind == JsonValueKind.False) { val = 0; return true; }
            if (elem.ValueKind == JsonValueKind.String &&
                int.TryParse(elem.GetString(), NumberStyles.Integer, CultureInfo.InvariantCulture, out val))
                return true;
            val = 0;
            return false;
        }
    }

    private static int? GetTagInt(Dictionary<int, int> tagsDict, GameTag tag) =>
        tagsDict != null && tagsDict.TryGetValue((int)tag, out int v) ? v : null;

    private static List<Race> ParseRaces(JsonElement obj)
    {
        var result = new List<Race>();
        if (TryGetPropertyIgnoreCase(obj, "races", out var arr) && arr.ValueKind == JsonValueKind.Array)
        {
            foreach (var elem in arr.EnumerateArray())
            {
                var r = ParseOneRace(elem);
                if (r != Race.INVALID && !result.Contains(r)) result.Add(r);
            }
        }
        if (result.Count == 0 && TryGetPropertyIgnoreCase(obj, "race", out var single))
        {
            if (single.ValueKind == JsonValueKind.Array)
            {
                foreach (var elem in single.EnumerateArray())
                {
                    var r = ParseOneRace(elem);
                    if (r != Race.INVALID && !result.Contains(r)) result.Add(r);
                }
            }
            else
            {
                var r = ParseOneRace(single);
                if (r != Race.INVALID) result.Add(r);
            }
        }
        return result;

        static Race ParseOneRace(JsonElement elem)
        {
            if (elem.ValueKind == JsonValueKind.Number && elem.TryGetInt32(out int num) &&
                Enum.IsDefined(typeof(Race), num))
                return (Race)num;
            if (elem.ValueKind == JsonValueKind.String)
            {
                string raw = elem.GetString()?.Trim().ToUpperInvariant() ?? "";
                if (raw == "MECH") return Race.MECHANICAL;
                if (raw == "QUILLBOAR") return Race.QUILBOAR;
                if (Enum.TryParse<Race>(raw, ignoreCase: true, out var parsed)) return parsed;
            }
            return Race.INVALID;
        }
    }

    private static int ParseSpellSchool(JsonElement obj)
    {
        if (!TryGetPropertyIgnoreCase(obj, "spellSchool", out var prop)) return 0;
        if (prop.ValueKind == JsonValueKind.Number && prop.TryGetInt32(out int num)) return Math.Clamp(num, 0, 7);
        if (prop.ValueKind == JsonValueKind.String)
        {
            return (prop.GetString()?.Trim().ToUpperInvariant()) switch
            {
                "ARCANE" => 1,
                "FIRE" => 2,
                "FROST" => 3,
                "NATURE" => 4,
                "HOLY" => 5,
                "SHADOW" => 6,
                "FEL" => 7,
                _ => 0
            };
        }
        return 0;
    }

    private static List<string> ParseMechanics(JsonElement obj)
    {
        var result = new List<string>();
        if (!TryGetPropertyIgnoreCase(obj, "mechanics", out var prop)) return result;
        if (prop.ValueKind == JsonValueKind.Array)
        {
            foreach (var elem in prop.EnumerateArray())
                if (elem.ValueKind == JsonValueKind.String && !string.IsNullOrWhiteSpace(elem.GetString()))
                    result.Add(elem.GetString());
        }
        else if (prop.ValueKind == JsonValueKind.Object)
        {
            foreach (var item in prop.EnumerateObject())
                if (item.Value.ValueKind == JsonValueKind.True ||
                    (item.Value.ValueKind == JsonValueKind.Number && item.Value.TryGetInt32(out int v) && v != 0))
                    result.Add(item.Name);
        }
        return result;
    }

    private static Dictionary<PlayReq, int> ParsePlayRequirements(JsonElement obj)
    {
        var result = new Dictionary<PlayReq, int>();
        if (!TryGetPropertyIgnoreCase(obj, "playRequirements", out var prop)) return result;

        if (prop.ValueKind == JsonValueKind.Object)
        {
            foreach (var kv in prop.EnumerateObject())
            {
                if (TryParsePlayReq(kv.Name, out var req))
                {
                    int param = kv.Value.ValueKind == JsonValueKind.Number && kv.Value.TryGetInt32(out int p) ? p : 0;
                    result[req] = param;
                }
            }
        }
        else if (prop.ValueKind == JsonValueKind.Array)
        {
            foreach (var elem in prop.EnumerateArray())
            {
                if (elem.ValueKind == JsonValueKind.String)
                {
                    if (TryParsePlayReq(elem.GetString(), out var req))
                        result[req] = 0;
                }
                else if (elem.ValueKind == JsonValueKind.Object)
                {
                    string name = GetString(elem, "req") ?? GetString(elem, "reqId") ?? GetString(elem, "id") ?? GetString(elem, "name");
                    int? num = GetInt(elem, "req") ?? GetInt(elem, "reqId") ?? GetInt(elem, "id");
                    int param = GetInt(elem, "param") ?? GetInt(elem, "value") ?? 0;
                    if (name != null && TryParsePlayReq(name, out var req))
                        result[req] = param;
                    else if (num.HasValue && Enum.IsDefined(typeof(PlayReq), num.Value))
                        result[(PlayReq)num.Value] = param;
                }
            }
        }
        return result;

        static bool TryParsePlayReq(string raw, out PlayReq req)
        {
            req = default;
            if (string.IsNullOrWhiteSpace(raw)) return false;
            string trimmed = raw.Trim();
            if (int.TryParse(trimmed, NumberStyles.Integer, CultureInfo.InvariantCulture, out int id) &&
                Enum.IsDefined(typeof(PlayReq), id))
            {
                req = (PlayReq)id;
                return true;
            }
            return Enum.TryParse(trimmed, ignoreCase: true, out req);
        }
    }

    private static bool TryGetPropertyIgnoreCase(JsonElement obj, string name, out JsonElement value)
    {
        if (obj.ValueKind == JsonValueKind.Object)
        {
            if (obj.TryGetProperty(name, out value)) return true;
            foreach (var prop in obj.EnumerateObject())
                if (string.Equals(prop.Name, name, StringComparison.OrdinalIgnoreCase))
                {
                    value = prop.Value;
                    return true;
                }
        }
        value = default;
        return false;
    }

    private static string GetString(JsonElement obj, string name) =>
        TryGetPropertyIgnoreCase(obj, name, out var prop) && prop.ValueKind == JsonValueKind.String
            ? prop.GetString()
            : null;

    private static int? GetInt(JsonElement obj, string name)
    {
        if (!TryGetPropertyIgnoreCase(obj, name, out var prop)) return null;
        if (prop.ValueKind == JsonValueKind.Number && prop.TryGetInt32(out int v)) return v;
        if (prop.ValueKind == JsonValueKind.String &&
            int.TryParse(prop.GetString(), NumberStyles.Integer, CultureInfo.InvariantCulture, out int parsed))
            return parsed;
        return null;
    }

    private static bool? GetBool(JsonElement obj, string name)
    {
        if (!TryGetPropertyIgnoreCase(obj, name, out var prop)) return null;
        if (prop.ValueKind == JsonValueKind.True) return true;
        if (prop.ValueKind == JsonValueKind.False) return false;
        if (prop.ValueKind == JsonValueKind.Number && prop.TryGetInt32(out int v)) return v != 0;
        return null;
    }
}

internal static partial class TurnValueExperiment
{
    public static int WildAdvisorSmoke(string[] args)
    {
        static void Assert(bool cond, string msg)
        {
            if (!cond) throw new InvalidOperationException("wild-advisor-smoke failed: " + msg);
        }

        Assert(!WildMetadataRegistry.IsEnabled, "Standard default must not enable WildMetadataRegistry");

        const string overlayJson = """
        {
          "cards": [
            { "cardId": "TOY_518", "dbfId": 103548, "name_zh": "宝藏经销商", "name": "Treasure Distributor", "cardType": "MINION", "cost": 1, "attack": 1, "health": 2, "cardClass": "NEUTRAL", "race": "PIRATE", "rarity": "COMMON" },
            { "cardId": "YOD_022", "dbfId": 56100, "name_zh": "冒进的艇长", "name": "Risky Skipper", "cardType": "MINION", "cost": 1, "attack": 1, "health": 3, "cardClass": "WARRIOR", "race": "PIRATE", "rarity": "RARE" },
            { "cardId": "BT_124", "dbfId": 56512, "name_zh": "海盗藏品", "name": "Corsair Cache", "cardType": "SPELL", "cost": 2, "cardClass": "WARRIOR", "rarity": "RARE" },
            { "cardId": "DRG_056", "dbfId": 55401, "name_zh": "空降歹徒", "name": "Parachute Brigand", "cardType": "MINION", "cost": 2, "attack": 2, "health": 2, "cardClass": "NEUTRAL", "race": "PIRATE", "rarity": "COMMON" },
            { "cardId": "REV_332", "dbfId": 78142, "name_zh": "心能提取者", "name": "Anima Extractor", "cardType": "MINION", "cost": 2, "attack": 1, "health": 4, "cardClass": "WARRIOR", "rarity": "COMMON" },
            { "cardId": "CS3_008", "dbfId": 103098, "name_zh": "血帆桨手", "name": "Bloodsail Deckhand", "cardType": "MINION", "cost": 1, "attack": 2, "health": 1, "cardClass": "WARRIOR", "race": "PIRATE", "rarity": "COMMON", "mechanics": ["BATTLECRY"] },
            { "cardId": "VAC_938", "dbfId": 107181, "name_zh": "粗暴的猢狲", "name": "Hozen Roughhouser", "cardType": "MINION", "cost": 3, "attack": 2, "health": 4, "cardClass": "NEUTRAL", "race": "PIRATE", "rarity": "COMMON" },
            { "cardId": "REV_018", "dbfId": 79767, "name_zh": "雷纳索尔王子", "name": "Prince Renathal", "cardType": "MINION", "cost": 3, "attack": 3, "health": 4, "cardClass": "NEUTRAL", "rarity": "LEGENDARY" },
            { "cardId": "ETC_080", "dbfId": 90749, "name_zh": "精英牛头人酋长，乐队经理", "name": "E.T.C., Band Manager", "cardType": "MINION", "cost": 4, "attack": 4, "health": 4, "cardClass": "NEUTRAL", "rarity": "LEGENDARY", "mechanics": ["BATTLECRY"] },
            { "id": "WW_0700", "dbf": 103471, "name": "Reno, Lone Ranger", "cardType": "HERO", "cost": 8, "health": 30, "armor": 5, "cardClass": "NEUTRAL", "mechanics": ["BATTLECRY", "HERO"], "tags": [[203, 5], [292, 5], [380, 103472]] },
            { "id": "WW_0700p", "dbf": 103472, "name": "Reno's Handcannon", "cardType": "HERO_POWER", "cost": 2, "cardClass": "NEUTRAL", "collectible": false },
            { "id": "TEST_NOHP_HERO", "dbf": 990001, "name": "NoHP Hero", "cardType": "HERO", "cost": 5, "health": 30, "armor": 5, "cardClass": "WARRIOR", "tags": [[203, 5]] },
            { "id": "TEST_MALY", "dbf": 990002, "name": "Test High SpellPower", "cardType": "MINION", "cost": 9, "attack": 4, "health": 12, "cardClass": "NEUTRAL", "mechanics": ["SPELLPOWER"], "tags": [[192, 5], [203, 5], [480, 1]] },
            { "id": "TEST_META_SPELL", "dbf": 990004, "name": "Test Meta Spell", "cardType": "SPELL", "cost": 2, "cardClass": "WARRIOR" }
          ]
        }
        """;

        string tempPath = Path.Combine(Path.GetTempPath(), $"hp-wild-overlay-{Guid.NewGuid():N}.json");
        try
        {
            File.WriteAllText(tempPath, overlayJson);
            WildMetadataRegistry.Initialize(tempPath);
            Assert(WildMetadataRegistry.IsEnabled && WildMetadataRegistry.Count >= 9,
                $"expected >=9 overlay cards, got {WildMetadataRegistry.Count}");

            var meta = ExperimentMeta.Load("black-empire");
            const string notPirateWarriorCode = "AAEBAYwWBvsPkbwCwLkD69YHstgHq+AHDOmwA6S2A6+gBL7iBLqlBvyoBq3FBqbgB6fgB6jgB6ngB/vgBwAA";
            var deck = ImportedDeck.Parse("不是海盗战", notPirateWarriorCode, meta, allowWild: true);
            Assert(deck.Format == FormatType.FT_WILD && deck.Main.Length == 30,
                $"expected FT_WILD 30 cards, got {deck.Format} {deck.Main.Length}");
            var deckIds = deck.Main.Select(c => c.Id).ToArray();
            Assert(deckIds.Contains("TOY_518") && deckIds.Contains("YOD_022") && deckIds.Contains("BT_124"),
                "decoded deck missing TOY_518/YOD_022/BT_124");
            Assert(!deckIds.Contains("CS2_182") && !deckIds.Contains("GAME_005"),
                "decoded deck unexpectedly substituted CS2_182 or GAME_005");
            Assert(deck.Main.All(c => c.Implemented && !WildMetadataRegistry.IsMetadataOnly(c)),
                "不是海盗战 must be 30/30 Implemented and non-MetadataOnly");
            Assert(!WildMetadataRegistry.IsMetadataOnly(deck.Main.First(c => c.Id == "CFM_637")),
                "CFM_637 is implemented and must not be MetadataOnly");
            Assert(WildMetadataRegistry.IsMetadataOnly(WildMetadataRegistry.TryByCardId("REV_018")),
                "REV_018 should remain MetadataOnly");

            // Also verify 40-card Renathal (REV_018) + ETC_080 Sideboard decoding works smoothly.
            string renathalEtcCode = BuildTestWildDeckCode(2828, new[]
            {
                (79767, 1), // REV_018
                (90749, 1), // ETC_080
                (56512, 2), // BT_124
                (56100, 2), // YOD_022
                (103548, 2), // TOY_518
                (55401, 2), // DRG_056
                (78142, 2), // REV_332
                (103098, 2), // CS3_008
                (107181, 2), // VAC_938
                (127099, 2), // CAP_107
                (127016, 2), // CAP_104
                (127014, 2), // CAP_102
                (127015, 2), // CAP_103
                (127017, 2), // CAP_105
                (69679, 2), // CORE_NEW1_027
                (2043, 2), // GVG_075
                (127019, 1), // CAP_106
                (126002, 1), // JAIL_384
                (125803, 1), // JAIL_421
                (40465, 1), // CFM_637
                (401, 2), // CS2_106
                (940, 2), // CS2_114
                (636, 2) // EX1_400
            }, new[] { (56512, 1, 90749), (56100, 1, 90749), (103548, 1, 90749) });
            var renathalDeck = ImportedDeck.Parse("RenathalETC", renathalEtcCode, meta, allowWild: true);
            Assert(renathalDeck.Main.Length == 40, $"expected 40 cards, got {renathalDeck.Main.Length}");
            Assert(renathalDeck.Sideboards.TryGetValue("ETC_080", out var etcBand) && etcBand.Length == 3,
                "ETC_080 sideboard did not decode 3 cards");

            var req = new AdvisorRequest
            {
                Type = "advise",
                MatchId = 88,
                Turn = 5,
                WeWentFirst = true,
                IsOwnTurn = true,
                DeckCode = notPirateWarriorCode,
                OwnHero = new LiveHeroDto
                {
                    EntityId = 10, Class = "WARRIOR", CardId = "HERO_01a", BaseHealth = 30,
                    BaseMana = 5, UsedMana = 0, TempMana = 0, HeroPowerId = "HERO_01bp", HeroPowerEntityId = 11
                },
                EnemyHero = new LiveHeroDto
                {
                    EntityId = 20, Class = "MAGE", CardId = "HERO_08", BaseHealth = 30,
                    BaseMana = 4, UsedMana = 0, HeroPowerId = "HERO_08bp", HeroPowerEntityId = 21
                },
                OwnHand =
                [
                    new LiveHandCardDto { EntityId = 101, CardId = "TOY_518", CardType = "MINION", Cost = 1, Attack = 1, Health = 2 },
                    new LiveHandCardDto { EntityId = 102, CardId = "TEST_META_SPELL", CardType = "SPELL", Cost = 2 },
                    new LiveHandCardDto { EntityId = 103, CardId = "CAP_107", CardType = "MINION", Cost = 1, Attack = 3, Health = 1 }
                ],
                OwnBoard =
                [
                    new LiveBoardEntityDto { EntityId = 201, CardId = "REV_018", Cost = 3, Attack = 3, Health = 4, NumTurnsInPlay = 1 }
                ],
                EnemyBoard = [],
                OwnDeckRemaining = ["TOY_518", "BT_124", "CAP_102", "CFM_637"],
                EnemyHandCount = 4,
                EnemyDeckCount = 20
            };

            var warnings = new List<string>();
            var severeWarnings = new List<string>();
            var metaCards = new HashSet<string>(StringComparer.Ordinal);
            var liveIds = new Dictionary<int, int>();
            var game = BuildLiveSnapshot(req, meta, warnings, out _, liveIds, ownTurn: true,
                wildMode: true, metaCards, severeWarnings);
            Assert(game.FormatType == FormatType.FT_WILD, $"expected FT_WILD, got {game.FormatType}");
            Assert(severeWarnings.Count == 0, $"unexpected severe warnings: {string.Join("; ", severeWarnings)}");
            Assert(metaCards.Contains("REV_018") && metaCards.Contains("TEST_META_SPELL") && !metaCards.Contains("TOY_518"),
                $"metadataOnlySet mismatch: {string.Join(",", metaCards)}");
            Assert(game.Player1.DeckZone.Any(e => e.Card.Id == "TOY_518") &&
                   game.Player1.DeckZone.Any(e => e.Card.Id == "BT_124") &&
                   !game.Player1.DeckZone.Any(e => e.Card.Id == "CS2_182"),
                "OwnDeckRemaining did not preserve real wild CardIds");

            var brain = V7SearchBrain(new Dictionary<string, string>());
            var trace = new AutoMatchTrace(42, deck, deck, brain, captureOpening: false, privileged: false);
            trace.Log(1).MarkHistorySynchronized(game);
            trace.Log(2).MarkHistorySynchronized(game);
            trace.BeforeDecision(game);
            var facts = trace.Facts(game, game.Player1);
            var encoded = EncodeAutoState(game, game.Player1, facts, req.OppPlayed,
                trace.Temporal(game, game.Player1, facts, req.OppPlayed), trace.Log(1).TurnStep, out _, AutoAdvisorDeck(req));
            var tokenIds = encoded.Tokens.Select(t => t.CardId).ToHashSet(StringComparer.Ordinal);
            Assert(tokenIds.Contains("TOY_518") && tokenIds.Contains("REV_018") && tokenIds.Contains("TEST_META_SPELL"),
                $"AutoToken.CardId missing wild cards: {string.Join(",", tokenIds)}");
            Assert(!tokenIds.Contains("CS2_182") && !tokenIds.Contains("GAME_005"),
                $"AutoToken.CardId polluted with placeholder: {string.Join(",", tokenIds)}");
            var deckAtomIds = encoded.OwnDeck.Select(d => d.Id).ToHashSet(StringComparer.Ordinal);
            Assert(deckAtomIds.Contains("TOY_518") && deckAtomIds.Contains("BT_124") && !deckAtomIds.Contains("CS2_182"),
                "AutoState.OwnDeck lost real wild CardId or leaked CS2_182");

            // Ensure FairBotState materialization with ExplicitOwnDeck resolves MetadataOnly cards cleanly.
            var explicitDeck = AutoAdvisorDeck(req).ToDictionary(c => c.Id, c => c.Count, StringComparer.Ordinal);
            var fair = FairBotState.CreateTemplate(game, 1, DeckStyle.Control, new FairOptions
            {
                TrackOwnDeck = true, Observations = trace.Ledger(1), RemoveOpponentSecrets = true,
                MaterializeOwnDeckTriggers = true, ExplicitOwnDeck = explicitDeck,
                ShowOwnCarriedCards = true, ShowPublicCaptures = true
            }).Instantiate(101);
            Assert(fair.CanExpand && fair.FingerprintGame.Player1.DeckZone.Any(e => e.Card.Id == "TOY_518"),
                "FairBotState failed to materialize MetadataOnly card in ExplicitOwnDeck");

            // Play TEST_META_SPELL (cost 2 MetadataOnly spell) and verify mana goes 5 -> 3 (NO +1 coin mana!).
            var metaSpellTask = game.Player1.Options().FirstOrDefault(t =>
                t.PlayerTaskType == SabberStoneCore.Tasks.PlayerTasks.PlayerTaskType.PLAY_CARD &&
                t.Source?.Card.Id == "TEST_META_SPELL");
            Assert(metaSpellTask != null, "TEST_META_SPELL was not playable in live snapshot");
            Assert(game.Process(metaSpellTask), "playing MetadataOnly spell TEST_META_SPELL failed");
            Assert(game.Player1.RemainingMana == 3 && game.Player1.UsedMana == 2 && game.Player1.TemporaryMana == 0,
                $"TEST_META_SPELL altered mana unexpectedly: rem={game.Player1.RemainingMana}, used={game.Player1.UsedMana}, temp={game.Player1.TemporaryMana}");
            Assert(game.Player1.GraveyardZone.Any(e => e.Card.Id == "TEST_META_SPELL"),
                "TEST_META_SPELL did not move to graveyard after cast");

            // Verify HasTouchedMetadataOnly distinguishes untouched hand/deck MetadataOnly vs played/board MetadataOnly.
            req.OwnBoard = [];
            var cleanBoardGame = BuildLiveSnapshot(req, meta, new List<string>(), out _, liveIds, ownTurn: true,
                wildMode: true, new HashSet<string>(), new List<string>());
            Assert(!HasBoardOrSecretMetadataOnly(cleanBoardGame), "hand-only MetadataOnly flagged board aura");
            var playCap = BotAction.From(cleanBoardGame.Player1.Options().First(t =>
                t.PlayerTaskType == SabberStoneCore.Tasks.PlayerTasks.PlayerTaskType.PLAY_CARD && t.Source?.Card.Id == "CAP_107"));
            var playMetaSpell = BotAction.From(cleanBoardGame.Player1.Options().First(t =>
                t.PlayerTaskType == SabberStoneCore.Tasks.PlayerTasks.PlayerTaskType.PLAY_CARD && t.Source?.Card.Id == "TEST_META_SPELL"));
            var endTurn = BotAction.From(cleanBoardGame.Player1.Options().First(t =>
                t.PlayerTaskType == SabberStoneCore.Tasks.PlayerTasks.PlayerTaskType.END_TURN));
            var cleanFair = FairBotState.Create(cleanBoardGame, 1, 77, DeckStyle.Control);
            Assert(!HasTouchedMetadataOnly(cleanFair, cleanBoardGame, [playCap, endTurn]),
                "playing implemented CAP_107 falsely marked touchedMetadataOnly=true");
            Assert(HasTouchedMetadataOnly(cleanFair, cleanBoardGame, [playMetaSpell, endTurn]),
                "playing MetadataOnly TEST_META_SPELL failed to mark touchedMetadataOnly=true");

            // P2 tag parsing verification: tags[192]=5, tags[203]=5, tags[480]=1, tags[380]=103472.
            var testMaly = WildMetadataRegistry.TryByCardId("TEST_MALY");
            Assert(testMaly != null && testMaly.SpellPower == 5 && testMaly.Rarity == Rarity.LEGENDARY &&
                   testMaly.MultiClassGroup == 1,
                $"tags parsing failed on TEST_MALY: sp={testMaly?.SpellPower}, rarity={testMaly?.Rarity}, mcg={testMaly?.MultiClassGroup}");

            // P0 #3a: Play MetadataOnly Hero card WW_0700 (heroPowerDbfId=103472) and TEST_NOHP_HERO (heroPowerDbfId=0).
            foreach (string heroId in new[] { "WW_0700", "TEST_NOHP_HERO" })
            {
                var heroReq = new AdvisorRequest
                {
                    Type = "advise", MatchId = 89, Turn = 10, WeWentFirst = true, IsOwnTurn = true,
                    DeckCode = notPirateWarriorCode,
                    OwnHero = new LiveHeroDto
                    {
                        EntityId = 10, Class = "WARRIOR", CardId = "HERO_01a", BaseHealth = 30,
                        BaseMana = 10, UsedMana = 0, HeroPowerId = "HERO_01bp", HeroPowerEntityId = 11
                    },
                    EnemyHero = new LiveHeroDto
                    {
                        EntityId = 20, Class = "MAGE", CardId = "HERO_08", BaseHealth = 30,
                        BaseMana = 8, UsedMana = 0, HeroPowerId = "HERO_08bp", HeroPowerEntityId = 21
                    },
                    OwnHand = [new LiveHandCardDto { EntityId = 301, CardId = heroId, CardType = "HERO", Cost = 8 }],
                    OwnDeckRemaining = ["TOY_518"], EnemyHandCount = 2, EnemyDeckCount = 10
                };
                var heroGame = BuildLiveSnapshot(heroReq, meta, new List<string>(), out _, new Dictionary<int, int>(),
                    ownTurn: true, wildMode: true, new HashSet<string>(), new List<string>());
                var playHeroTask = heroGame.Player1.Options().FirstOrDefault(t =>
                    t.PlayerTaskType == SabberStoneCore.Tasks.PlayerTasks.PlayerTaskType.PLAY_CARD &&
                    t.Source?.Card.Id == heroId);
                Assert(playHeroTask != null, $"MetadataOnly hero {heroId} was not playable");
                Assert(heroGame.Process(playHeroTask), $"playing MetadataOnly hero {heroId} failed");
                Assert(heroGame.Player1.Hero.Card.Id == heroId && heroGame.Player1.Hero.HeroPower != null,
                    $"playing MetadataOnly hero {heroId} did not update hero/heroPower");
            }

            // P0 #3b: Unimplemented ChooseOne card with missing options clears CHOOSE_ONE so Controller.Options() never crashes.
            var rawChooseOne = new Card("TEST_MISSING_CHOOSE_ONE", 990003,
                new Tag[]
                {
                    new(GameTag.CARDNAME, "Test Missing ChooseOne"),
                    new(GameTag.CARDTYPE, (int)CardType.SPELL),
                    new(GameTag.COST, 1),
                    new(GameTag.CLASS, (int)CardClass.DRUID),
                    new(GameTag.CHOOSE_ONE, 1)
                },
                new Dictionary<PlayReq, int>(), Array.Empty<string>(), Array.Empty<Tag>(), preserveText: true);
            rawChooseOne.Implemented = false;
            var safeChooseOne = WildMetadataRegistry.GetOrCreateMetadataOnlyFromCard(rawChooseOne);
            Assert(!safeChooseOne.ChooseOne && !safeChooseOne.Tags.ContainsKey(GameTag.CHOOSE_ONE),
                "GetOrCreateMetadataOnlyFromCard failed to clear CHOOSE_ONE on missing options");
            var coEntity = SabberStoneCore.Model.Entities.Entity.FromCard(cleanBoardGame.Player1, safeChooseOne,
                new Dictionary<GameTag, int> { [GameTag.ZONE] = (int)Zone.HAND }, cleanBoardGame.Player1.HandZone);
            var coOptions = cleanBoardGame.Player1.Options();
            Assert(coOptions.Any(t => t.Source == coEntity), "safe ChooseOne MetadataOnly card missing play option");

            // P1 #3b: Wild transformed hero / hero power recorded in fidelity.metadataOnlyCards and flagged non-highFidelity.
            var transformedReq = new AdvisorRequest
            {
                Type = "advise", MatchId = 90, Turn = 9, WeWentFirst = true, IsOwnTurn = true,
                DeckCode = notPirateWarriorCode,
                OwnHero = new LiveHeroDto
                {
                    EntityId = 10, Class = "WARRIOR", CardId = "WW_0700", BaseHealth = 30, Armor = 5,
                    BaseMana = 9, UsedMana = 0, HeroPowerId = "WW_0700p", HeroPowerEntityId = 11
                },
                EnemyHero = new LiveHeroDto
                {
                    EntityId = 20, Class = "HUNTER", CardId = "AV_113", BaseHealth = 30, Armor = 5,
                    BaseMana = 8, UsedMana = 0, HeroPowerId = "AV_113p", HeroPowerEntityId = 21
                },
                OwnHand = [], OwnBoard = [], EnemyBoard = [], OwnDeckRemaining = [], OwnDeckCount = 5,
                EnemyHandCount = 3, EnemyDeckCount = 12
            };
            var transformedMeta = new HashSet<string>(StringComparer.Ordinal);
            var transformedGame = BuildLiveSnapshot(transformedReq, meta, new List<string>(), out _, new Dictionary<int, int>(),
                ownTurn: true, wildMode: true, transformedMeta, new List<string>());
            Assert(transformedMeta.Contains("WW_0700") && transformedMeta.Contains("WW_0700p") &&
                   transformedMeta.Contains("AV_113") && transformedMeta.Contains("AV_113p"),
                $"transformed wild heroes/powers missing from metadataOnlyCards: {string.Join(",", transformedMeta)}");
            Assert(HasBoardOrSecretMetadataOnly(transformedGame),
                "transformed wild hero/heroPower did not mark HasBoardOrSecretMetadataOnly=true");

            // P1 #4: OwnDeckCount=10 with OwnDeckRemaining=[] avoids false fatigue, enables Tradeable, and does not pollute OwnDeck.
            var deckCountReq = new AdvisorRequest
            {
                Type = "advise", MatchId = 91, Turn = 5, WeWentFirst = true, IsOwnTurn = true,
                DeckCode = notPirateWarriorCode,
                OwnHero = new LiveHeroDto
                {
                    EntityId = 10, Class = "WARRIOR", CardId = "HERO_01a", BaseHealth = 30,
                    BaseMana = 5, UsedMana = 0, HeroPowerId = "HERO_01bp", HeroPowerEntityId = 11
                },
                EnemyHero = new LiveHeroDto
                {
                    EntityId = 20, Class = "MAGE", CardId = "HERO_08", BaseHealth = 30,
                    BaseMana = 4, UsedMana = 0, HeroPowerId = "HERO_08bp", HeroPowerEntityId = 21
                },
                OwnHand =
                [
                    new LiveHandCardDto { EntityId = 401, CardId = "TOY_518", CardType = "MINION", Cost = 1, Attack = 1, Health = 2, Tradeable = true }
                ],
                OwnDeckRemaining = [],
                OwnDeckCount = 10,
                EnemyHandCount = 3, EnemyDeckCount = 10
            };
            var deckCountGame = BuildLiveSnapshot(deckCountReq, meta, new List<string>(), out _, new Dictionary<int, int>(),
                ownTurn: true, wildMode: true, new HashSet<string>(), new List<string>());
            Assert(deckCountGame.Player1.DeckZone.Count == 10,
                $"expected OwnDeckCount=10 in DeckZone, got {deckCountGame.Player1.DeckZone.Count}");
            Assert(deckCountGame.Player1[GameTag.FATIGUE] == 0 && deckCountGame.Player1.Hero.Damage == 0,
                "unexpected fatigue before draw");
            var tradeTask = deckCountGame.Player1.Options().FirstOrDefault(t =>
                t.PlayerTaskType == SabberStoneCore.Tasks.PlayerTasks.PlayerTaskType.TRADE_CARD);
            Assert(tradeTask != null, "TradeCardTask was not valid when OwnDeckCount=10");
            int hpBeforeTrade = deckCountGame.Player1.Hero.Health;
            Assert(deckCountGame.Process(tradeTask), "TradeCardTask failed with OwnDeckCount=10");
            Assert(deckCountGame.Player1.Hero.Health == hpBeforeTrade && deckCountGame.Player1[GameTag.FATIGUE] == 0,
                "TradeCardTask caused false fatigue damage");
            var deckCountTrace = new AutoMatchTrace(43, deck, deck, brain, captureOpening: false, privileged: false);
            deckCountTrace.Log(1).MarkHistorySynchronized(deckCountGame);
            deckCountTrace.Log(2).MarkHistorySynchronized(deckCountGame);
            deckCountTrace.BeforeDecision(deckCountGame);
            var deckCountFacts = deckCountTrace.Facts(deckCountGame, deckCountGame.Player1);
            var deckCountEncoded = EncodeAutoState(deckCountGame, deckCountGame.Player1, deckCountFacts, [],
                deckCountTrace.Temporal(deckCountGame, deckCountGame.Player1, deckCountFacts, []),
                deckCountTrace.Log(1).TurnStep, out _, AutoAdvisorDeck(deckCountReq, wildMode: true));
            Assert(!deckCountEncoded.OwnDeck.Any(a => a.Id == WildMetadataRegistry.UnknownDeckCardId),
                "WILD_UNKNOWN_DECK polluted AutoState.OwnDeck");

            // P2: ImportedDeck unknown wild hero skin DBF tolerance via fallbackHeroClass.
            string unknownHeroSkinDeckCode = BuildTestWildDeckCode(999999, new[]
            {
                (56512, 2), (56100, 2), (103548, 2), (55401, 2), (78142, 2),
                (103098, 2), (107181, 2), (127099, 2), (127016, 2), (127014, 2),
                (127015, 2), (127017, 2), (69679, 2), (2043, 2), (401, 2)
            }, []);
            var skinFallbackDeck = ImportedDeck.Parse("UnknownSkin", unknownHeroSkinDeckCode, meta,
                allowWild: true, fallbackHeroClass: CardClass.WARRIOR);
            Assert(skinFallbackDeck.Hero.Class == CardClass.WARRIOR && skinFallbackDeck.Main.Length == 30,
                $"unknown hero skin fallback failed: class={skinFallbackDeck.Hero.Class}, len={skinFallbackDeck.Main.Length}");

            // P0 #4: BuildTopPaths losing-game EV vs non-EV delta calibration & ordering.
            var searchGame = BuildLiveSnapshot(new AdvisorRequest
            {
                Type = "advise", MatchId = 92, Turn = 4, WeWentFirst = true, IsOwnTurn = true,
                DeckCode = notPirateWarriorCode,
                OwnHero = new LiveHeroDto
                {
                    EntityId = 10, Class = "WARRIOR", CardId = "HERO_01a", BaseHealth = 30,
                    BaseMana = 4, UsedMana = 0, HeroPowerId = "HERO_01bp", HeroPowerEntityId = 11
                },
                EnemyHero = new LiveHeroDto
                {
                    EntityId = 20, Class = "MAGE", CardId = "HERO_08", BaseHealth = 30,
                    BaseMana = 4, UsedMana = 0, HeroPowerId = "HERO_08bp", HeroPowerEntityId = 21
                },
                OwnHand =
                [
                    new LiveHandCardDto { EntityId = 501, CardId = "CS2_182", CardType = "MINION", Cost = 4, Attack = 4, Health = 5 },
                    new LiveHandCardDto { EntityId = 502, CardId = "CAP_107", CardType = "MINION", Cost = 1, Attack = 3, Health = 1 }
                ],
                OwnDeckRemaining = ["CS2_182"], OwnDeckCount = 5, EnemyHandCount = 3, EnemyDeckCount = 10
            }, meta, new List<string>(), out _, new Dictionary<int, int>(), ownTurn: true, wildMode: true);
            var evVerifyEval = new BeamVerifyEvaluator
            {
                Prior = (_, _, a) => a.ActionType == AutoEnd ? -1f : 0f,
                Value = (st, _) =>
                {
                    // In losing position with delta_v_beta=1, EV finalist gets ~ -2.5f logit while another branch is also < 0.
                    bool playedCap = st.Tokens.Any(t => t.CardId == "CAP_107" && t.Zone is 4 or 5);
                    return playedCap ? -2.4f : -2.6f;
                }
            };
            var searchCfg = AutoSearch(new Dictionary<string, string>
            {
                ["search_mode"] = "gumbel",
                ["rollout_k"] = "4",
                ["gumbel_m"] = "4",
                ["eot_eval"] = "delta",
                ["q_norm"] = "minmax",
                ["delta_v_beta"] = "0.0",
                ["ev_rerank_top"] = "1",
                ["ev_worlds"] = "1",
                ["reply_mode"] = "none"
            });
            var searchTrace = new AutoMatchTrace(44, deck, deck, brain, captureOpening: false, privileged: false);
            searchTrace.BeforeDecision(searchGame);
            var searchPolicy = new AutoStoneSeatPolicy(evVerifyEval, 44, 1, deck, 0, 0, searchCfg, searchTrace, 0, 1);
            var searchTasks = AutoFilterActions(Legal(searchGame, 0), searchTrace.Facts(searchGame, searchGame.Player1), false);
            var searchLogits = searchTasks.Select(t => t.PlayerTaskType == SabberStoneCore.Tasks.PlayerTasks.PlayerTaskType.END_TURN ? -2f : 0f).ToArray();
            // Simulate a losing game rootValue = -2.5f where EV finalist is ProbToLogit(~0.08) and non-EV delta is near 0.
            var topPathResult = searchPolicy.ChooseGumbelSearch(searchGame, searchTasks, -2.5f, searchLogits,
                lethalPlausible: false, recordPolicy: false, capturePath: true);
            Assert(topPathResult.TopPaths is { Length: >= 2 }, "BuildTopPaths did not produce >=2 paths");
            Assert(topPathResult.TopPaths[0].IsEvProbability, "L1 should be an EV path");
            int firstNonEv = Array.FindIndex(topPathResult.TopPaths, p => !p.IsEvProbability);
            int lastEv = Array.FindLastIndex(topPathResult.TopPaths, p => p.IsEvProbability);
            Assert(firstNonEv < 0 || lastEv < firstNonEv, "EV paths must strictly rank before non-EV paths");
            for (int i = 1; i < topPathResult.TopPaths.Length; i++)
            {
                Assert(topPathResult.TopPaths[i].WinProb <= topPathResult.TopPaths[0].WinProb + 1e-9,
                    $"L{i + 1}.WinProb ({topPathResult.TopPaths[i].WinProb}) exceeded L1.WinProb ({topPathResult.TopPaths[0].WinProb})");
            }

            Console.WriteLine("wild-advisor-smoke: decoded 30-card & 40-card/ETC decks, hero/ChooseOne/OwnDeckCount/TopPaths calibration & per-line fidelity; PASS");
            return 0;
        }
        finally
        {
            WildMetadataRegistry.ResetForTest();
            if (File.Exists(tempPath)) File.Delete(tempPath);
        }
    }

    private static string BuildTestWildDeckCode(int heroDbf, (int Dbf, int Qty)[] cards, (int Dbf, int Qty, int Owner)[] sideboards)
    {
        using var ms = new MemoryStream();
        void WriteVarint(int value)
        {
            uint v = (uint)value;
            while (v >= 0x80)
            {
                ms.WriteByte((byte)((v & 0x7f) | 0x80));
                v >>= 7;
            }
            ms.WriteByte((byte)v);
        }
        ms.WriteByte(0);
        WriteVarint(1); // version
        WriteVarint(1); // FT_WILD
        WriteVarint(1); // 1 hero
        WriteVarint(heroDbf);
        foreach (int q in new[] { 1, 2 })
        {
            var group = cards.Where(c => c.Qty == q).ToArray();
            WriteVarint(group.Length);
            foreach (var (dbf, _) in group) WriteVarint(dbf);
        }
        var more = cards.Where(c => c.Qty > 2).ToArray();
        WriteVarint(more.Length);
        foreach (var (dbf, qty) in more) { WriteVarint(dbf); WriteVarint(qty); }
        ms.WriteByte((byte)(sideboards.Length > 0 ? 1 : 0));
        if (sideboards.Length > 0)
        {
            foreach (int q in new[] { 1, 2 })
            {
                var group = sideboards.Where(s => s.Qty == q).ToArray();
                WriteVarint(group.Length);
                foreach (var (dbf, _, owner) in group) { WriteVarint(dbf); WriteVarint(owner); }
            }
            var moreSides = sideboards.Where(s => s.Qty > 2).ToArray();
            WriteVarint(moreSides.Length);
            foreach (var (dbf, qty, owner) in moreSides) { WriteVarint(qty); WriteVarint(dbf); WriteVarint(owner); }
        }
        return Convert.ToBase64String(ms.ToArray());
    }
}
