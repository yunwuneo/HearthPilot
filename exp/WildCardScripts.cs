extern alias simulator;

using System.Collections.Concurrent;
using SabberStoneCore.Actions;
using SabberStoneCore.Auras;
using SabberStoneCore.Conditions;
using SabberStoneCore.Config;
using SabberStoneCore.EffectSystem;
using SabberStoneCore.Enchants;
using SabberStoneCore.Enums;
using SabberStoneCore.Model;
using SabberStoneCore.Model.Entities;
using SabberStoneCore.Tasks;
using SabberStoneCore.Tasks.PlayerTasks;
using SabberStoneCore.Tasks.SimpleTasks;
using SabberStoneCore.Triggers;
using Simulation = simulator::HsSim.Simulation;

internal static class WildCardScripts
{
    private static readonly SelfCondition IsPirateCondition =
        Cards.FromId("CFM_637").Power.Trigger.Condition;

    public static void Apply(ConcurrentDictionary<string, Card> byCardId, ConcurrentDictionary<int, Card> byDbfId)
    {
        ArgumentNullException.ThrowIfNull(byCardId);
        ArgumentNullException.ThrowIfNull(byDbfId);

        // Register synthetic enchantments before tasks resolve them via Cards.FromId(...).
        RegisterEnchantment(byCardId, "TOY_518e", "Treasure Distribution", new Power
        {
            Enchant = new Enchant(Effects.Attack_N(1))
        });
        RegisterEnchantment(byCardId, "REV_332e", "Extracted Anima", new Power
        {
            Enchant = new Enchant(Effects.AttackHealth_N(1))
        });
        RegisterEnchantment(byCardId, "BT_124e", "Corsair Cache", new Power
        {
            Enchant = new Enchant(Effects.Attack_N(1), new Effect(GameTag.DURABILITY, EffectOperator.ADD, 1))
        });
        RegisterEnchantment(byCardId, "VAC_938e", "Roughhousing", new Power
        {
            Enchant = new Enchant(Effects.AttackHealth_N(1))
        });
        RegisterEnchantment(byCardId, "CS3_008e", "Deckhand's Discount", new Power
        {
            Aura = new Aura(AuraType.HAND, Effects.ReduceCost(1)) { Condition = SelfCondition.IsWeapon },
            Trigger = new Trigger(TriggerType.PLAY_CARD)
            {
                TriggerSource = TriggerSource.FRIENDLY,
                Condition = SelfCondition.IsWeapon,
                SingleTask = RemoveEnchantmentTask.Task
            }
        });
        RegisterEnchantment(byCardId, "DMF_119e", "Nightfall", new Power
        {
            Enchant = new Enchant(Effects.AttackHealth_N(1))
        });

        // YOD_022 (Risky Skipper): After you play a minion, deal 1 damage to all minions.
        var yod022 = EnsureCard(byCardId, byDbfId, "YOD_022", 56100, "Risky Skipper",
            CardType.MINION, cost: 1, atk: 1, hp: 3, CardClass.WARRIOR, Race.PIRATE);
        yod022.Power = new Power
        {
            Trigger = new Trigger(TriggerType.AFTER_PLAY_MINION)
            {
                TriggerSource = TriggerSource.FRIENDLY,
                SingleTask = new DamageTask(1, EntityType.ALLMINIONS)
            }
        };
        yod022.Implemented = true;

        // TOY_518 (Treasure Distributor): After you summon a Pirate, give it +1 Attack.
        var toy518 = EnsureCard(byCardId, byDbfId, "TOY_518", 103548, "Treasure Distributor",
            CardType.MINION, cost: 1, atk: 1, hp: 2, CardClass.NEUTRAL, Race.PIRATE);
        toy518.Power = new Power
        {
            Trigger = new Trigger(TriggerType.AFTER_SUMMON)
            {
                TriggerSource = TriggerSource.MINIONS,
                Condition = IsPirateCondition,
                SingleTask = new AddEnchantmentTask("TOY_518e", EntityType.TARGET)
            }
        };
        toy518.Implemented = true;

        // CS3_008 / CORE_CS3_008 (Bloodsail Deckhand): Battlecry: The next weapon you play costs (1) less.
        var cs3008 = EnsureCard(byCardId, byDbfId, "CS3_008", 103098, "Bloodsail Deckhand",
            CardType.MINION, cost: 1, atk: 2, hp: 1, CardClass.WARRIOR, Race.PIRATE, battlecry: true);
        cs3008.Power = new Power
        {
            PowerTask = new AddEnchantmentTask("CS3_008e", EntityType.CONTROLLER)
        };
        cs3008.Implemented = true;

        var coreCs3008 = EnsureCard(byCardId, byDbfId, "CORE_CS3_008", 62462, "Bloodsail Deckhand",
            CardType.MINION, cost: 1, atk: 2, hp: 1, CardClass.WARRIOR, Race.PIRATE, battlecry: true, rarity: Rarity.COMMON);
        coreCs3008.Power = cs3008.Power;
        coreCs3008.Implemented = true;

        // REV_332 / CORE_REV_332 (Anima Extractor): Whenever a friendly minion takes damage, give a random minion in your hand +1/+1.
        var rev332 = EnsureCard(byCardId, byDbfId, "REV_332", 78142, "Anima Extractor",
            CardType.MINION, cost: 2, atk: 1, hp: 4, CardClass.WARRIOR, Race.INVALID);
        rev332.Power = new Power
        {
            Trigger = new Trigger(TriggerType.TAKE_DAMAGE)
            {
                TriggerSource = TriggerSource.MINIONS,
                SingleTask = ComplexTask.BuffRandomMinion(EntityType.HAND, "REV_332e")
            }
        };
        rev332.Implemented = true;

        var coreRev332 = EnsureCard(byCardId, byDbfId, "CORE_REV_332", 118084, "Anima Extractor",
            CardType.MINION, cost: 2, atk: 1, hp: 4, CardClass.WARRIOR, Race.INVALID, rarity: Rarity.COMMON);
        coreRev332.Power = rev332.Power;
        coreRev332.Implemented = true;

        // BT_124 (Corsair Cache): Draw a weapon. Give it +1/+1.
        var bt124 = EnsureCard(byCardId, byDbfId, "BT_124", 56512, "Corsair Cache",
            CardType.SPELL, cost: 2, atk: 0, hp: 0, CardClass.WARRIOR, Race.INVALID);
        bt124.Power = new Power
        {
            PowerTask = new CustomTask(static (g, c, s, t, stack) =>
            {
                var drawn = new EffectContext(g, c.Id, s.Id).DrawWhere(static x => x.Card.Type == CardType.WEAPON);
                if (drawn != null && drawn.Zone == c.HandZone)
                    Generic.AddEnchantmentBlock(g, Cards.FromId("BT_124e"), (IPlayable)s, drawn);
            })
        };
        bt124.Implemented = true;

        // VAC_938 (Hozen Roughhouser): Whenever another friendly Pirate attacks, give it +1/+1.
        var vac938 = EnsureCard(byCardId, byDbfId, "VAC_938", 107181, "Hozen Roughhouser",
            CardType.MINION, cost: 3, atk: 2, hp: 4, CardClass.NEUTRAL, Race.PIRATE);
        vac938.Power = new Power
        {
            Trigger = new Trigger(TriggerType.ATTACK)
            {
                TriggerSource = TriggerSource.MINIONS_EXCEPT_SELF,
                Condition = IsPirateCondition,
                SingleTask = new AddEnchantmentTask("VAC_938e", EntityType.TARGET)
            }
        };
        vac938.Implemented = true;

        // DRG_056 (Parachute Brigand): After you play a Pirate, summon this minion from your hand.
        var drg056 = EnsureCard(byCardId, byDbfId, "DRG_056", 55401, "Parachute Brigand",
            CardType.MINION, cost: 2, atk: 2, hp: 2, CardClass.NEUTRAL, Race.PIRATE);
        drg056.Power = new Power
        {
            Trigger = new Trigger(TriggerType.AFTER_PLAY_MINION)
            {
                TriggerActivation = TriggerActivation.HAND,
                TriggerSource = TriggerSource.FRIENDLY,
                Condition = IsPirateCondition,
                SingleTask = ComplexTask.Create(
                    new ConditionTask(EntityType.HERO, SelfCondition.IsNotBoardFull),
                    new FlagTask(true, new RemoveFromHand(EntityType.SOURCE)),
                    new FlagTask(true, new SummonTask()))
            }
        };
        drg056.Implemented = true;

        // VAC_940t (Felbeast): 1-mana 1/1 Demon token summoned by VAC_940 (Party Fiend).
        var vac940t = EnsureCard(byCardId, byDbfId, "VAC_940t", 107798, "Felbeast",
            CardType.MINION, cost: 1, atk: 1, hp: 1, CardClass.WARLOCK, Race.DEMON, collectible: false);
        vac940t.Implemented = true;

        // VAC_940 (Party Fiend): Battlecry: Summon two 1/1 Felbeasts. Deal 3 damage to your hero.
        var vac940 = EnsureCard(byCardId, byDbfId, "VAC_940", 107797, "Party Fiend",
            CardType.MINION, cost: 1, atk: 1, hp: 1, CardClass.WARLOCK, Race.DEMON,
            battlecry: true, rarity: Rarity.COMMON);
        vac940.Power = new Power
        {
            PowerTask = new CustomTask(static (g, c, s, t, stack) =>
            {
                new SummonTask("VAC_940t", 2).Process(g, c, s, t, stack);
                new DamageTask(3, EntityType.HERO).Process(g, c, s, t, stack);
            })
        };
        vac940.Implemented = true;

        // DMF_119 (Wicked Whispers): Discard your lowest Cost card. Give your minions +1/+1.
        var dmf119 = EnsureCard(byCardId, byDbfId, "DMF_119", 61648, "Wicked Whispers",
            CardType.SPELL, cost: 1, atk: 0, hp: 0, CardClass.WARLOCK, Race.INVALID,
            spellSchool: 6, rarity: Rarity.RARE);
        dmf119.Power = new Power
        {
            PowerTask = new CustomTask(static (g, c, s, t, stack) =>
            {
                if (!c.HandZone.IsEmpty)
                {
                    int minCost = int.MaxValue;
                    var tied = new List<IPlayable>(c.HandZone.Count);
                    for (int i = 0; i < c.HandZone.Count; i++)
                    {
                        var handCard = c.HandZone[i];
                        if (handCard.Cost < minCost)
                        {
                            minCost = handCard.Cost;
                            tied.Clear();
                            tied.Add(handCard);
                        }
                        else if (handCard.Cost == minCost)
                        {
                            tied.Add(handCard);
                        }
                    }
                    if (tied.Count > 0)
                        Generic.DiscardBlock(c, PickTiedCard(g, tied));
                }
                new AddEnchantmentTask("DMF_119e", EntityType.MINIONS).Process(g, c, s, t, stack);
            })
        };
        dmf119.Implemented = true;

        // SCH_147t (Boneweb Spider): 1-mana 2/1 Beast token summoned by SCH_147 (Boneweb Egg).
        var sch147t = EnsureCard(byCardId, byDbfId, "SCH_147t", 60256, "Boneweb Spider",
            CardType.MINION, cost: 1, atk: 2, hp: 1, CardClass.WARLOCK, Race.BEAST, collectible: false);
        sch147t.Implemented = true;

        // SCH_147 (Boneweb Egg): Deathrattle: Summon two 2/1 Spiders. If you discard this, trigger its Deathrattle.
        var sch147 = EnsureCard(byCardId, byDbfId, "SCH_147", 59605, "Boneweb Egg",
            CardType.MINION, cost: 2, atk: 0, hp: 2, CardClass.WARLOCK, Race.INVALID,
            deathrattle: true, rarity: Rarity.RARE);
        sch147.Power = new Power
        {
            DeathrattleTask = new SummonTask("SCH_147t", 2, SummonSide.DEATHRATTLE),
            Trigger = new Trigger(TriggerType.DISCARD)
            {
                TriggerActivation = TriggerActivation.HAND,
                TriggerSource = TriggerSource.SELF,
                SingleTask = new SummonTask("SCH_147t", 2)
            }
        };
        sch147.Implemented = true;

        // RLK_532 (Walking Dead): Taunt. If you discard this minion, summon it.
        var rlk532 = EnsureCard(byCardId, byDbfId, "RLK_532", 84248, "Walking Dead",
            CardType.MINION, cost: 3, atk: 2, hp: 5, CardClass.WARLOCK, Race.UNDEAD,
            taunt: true, rarity: Rarity.COMMON);
        rlk532.Power = new Power
        {
            Trigger = new Trigger(TriggerType.DISCARD)
            {
                TriggerActivation = TriggerActivation.HAND,
                TriggerSource = TriggerSource.SELF,
                SingleTask = new SummonTask("RLK_532")
            }
        };
        rlk532.Implemented = true;

        // RLK_534 (Soul Barrage): When you play or discard this, deal 5 damage randomly split among all enemies.
        var rlk534 = EnsureCard(byCardId, byDbfId, "RLK_534", 84267, "Soul Barrage",
            CardType.SPELL, cost: 4, atk: 0, hp: 0, CardClass.WARLOCK, Race.INVALID,
            spellSchool: 6, rarity: Rarity.RARE, affectedBySpellPower: true);
        var soulBarrageTask = SplitHits.Inline(5, ComplexTask.DamageRandomTargets(1, EntityType.ENEMIES, 1),
            deathProcessing: false, spellDmg: true);
        rlk534.Power = new Power
        {
            PowerTask = soulBarrageTask,
            Trigger = new Trigger(TriggerType.DISCARD)
            {
                TriggerActivation = TriggerActivation.HAND,
                TriggerSource = TriggerSource.SELF,
                SingleTask = soulBarrageTask
            }
        };
        rlk534.Implemented = true;

        // BT_300 (Hand of Gul'dan): When you play or discard this, draw 3 cards.
        var bt300 = EnsureCard(byCardId, byDbfId, "BT_300", 56501, "Hand of Gul'dan",
            CardType.SPELL, cost: 6, atk: 0, hp: 0, CardClass.WARLOCK, Race.INVALID,
            spellSchool: 6, rarity: Rarity.COMMON);
        bt300.Power = new Power
        {
            PowerTask = new DrawTask(3),
            Trigger = new Trigger(TriggerType.DISCARD)
            {
                TriggerActivation = TriggerActivation.HAND,
                TriggerSource = TriggerSource.SELF,
                SingleTask = new DrawTask(3)
            }
        };
        bt300.Implemented = true;

        // ULD_163 (Expired Merchant): Battlecry: Discard your highest Cost card. Deathrattle: Add 2 copies of it to your hand.
        var uld163 = EnsureCard(byCardId, byDbfId, "ULD_163", 53885, "Expired Merchant",
            CardType.MINION, cost: 2, atk: 2, hp: 1, CardClass.WARLOCK, Race.UNDEAD,
            battlecry: true, deathrattle: true, rarity: Rarity.RARE);
        uld163.Power = new Power
        {
            InfoCardId = "ULD_163e",
            PowerTask = new CustomTask(static (g, c, s, t, stack) =>
            {
                if (c.HandZone.IsEmpty) return;
                int maxCost = int.MinValue;
                var tied = new List<IPlayable>(c.HandZone.Count);
                for (int i = 0; i < c.HandZone.Count; i++)
                {
                    var handCard = c.HandZone[i];
                    if (handCard.Cost > maxCost)
                    {
                        maxCost = handCard.Cost;
                        tied.Clear();
                        tied.Add(handCard);
                    }
                    else if (handCard.Cost == maxCost)
                    {
                        tied.Add(handCard);
                    }
                }
                if (tied.Count == 0) return;
                var chosen = PickTiedCard(g, tied);
                if (chosen.Card.AssetId > 0)
                {
                    if (s[GameTag.TAG_SCRIPT_DATA_NUM_1] == 0)
                        s[GameTag.TAG_SCRIPT_DATA_NUM_1] = chosen.Card.AssetId;
                    else if (s[GameTag.TAG_SCRIPT_DATA_NUM_2] == 0)
                        s[GameTag.TAG_SCRIPT_DATA_NUM_2] = chosen.Card.AssetId;
                }
                Generic.DiscardBlock(c, chosen);
            }),
            DeathrattleTask = new CustomTask(static (g, c, s, t, stack) =>
            {
                int dbf1 = s[GameTag.TAG_SCRIPT_DATA_NUM_1];
                if (dbf1 > 0 && Cards.FromAssetId(dbf1) is { } card1)
                    new AddCardTo(card1, EntityType.HAND, 2).Process(g, c, s, t, stack);
                int dbf2 = s[GameTag.TAG_SCRIPT_DATA_NUM_2];
                if (dbf2 > 0 && Cards.FromAssetId(dbf2) is { } card2)
                    new AddCardTo(card2, EntityType.HAND, 2).Process(g, c, s, t, stack);
            })
        };
        uld163.Implemented = true;

        // LEG_RLK_744 / RLK_744 (Stitched Giant): Costs (1) less for each Corpse you've spent this game.
        var legRlk744 = EnsureCard(byCardId, byDbfId, "LEG_RLK_744", 130583, "Stitched Giant",
            CardType.MINION, cost: 9, atk: 8, hp: 8, CardClass.DEATHKNIGHT, Race.UNDEAD,
            rarity: Rarity.EPIC, unholyRunes: 1);
        legRlk744.Power = new Power
        {
            Aura = new AdaptiveCostEffect(static p => p.Controller[GameTag.CORPSES_SPENT_THIS_GAME])
        };
        legRlk744.Implemented = true;

        var rlk744 = EnsureCard(byCardId, byDbfId, "RLK_744", 82072, "Stitched Giant",
            CardType.MINION, cost: 9, atk: 8, hp: 8, CardClass.DEATHKNIGHT, Race.UNDEAD,
            rarity: Rarity.EPIC, unholyRunes: 1);
        rlk744.Power = legRlk744.Power;
        rlk744.Implemented = true;
    }

    private static IPlayable PickTiedCard(Game game, List<IPlayable> tied)
    {
        if (tied.Count == 1) return tied[0];
        var chosen = tied[game.Random.Next(tied.Count)];
        game.OnRandomHappened(true);
        return chosen;
    }

    private static void RegisterEnchantment(ConcurrentDictionary<string, Card> byCardId, string id, string name, Power power)
    {
        var tags = new Tag[]
        {
            new(GameTag.CARDNAME, name),
            new(GameTag.CARDTYPE, (int)CardType.ENCHANTMENT),
            new(GameTag.COST, 0),
            new(GameTag.CLASS, (int)CardClass.NEUTRAL)
        };
        var card = new Card(id, 0, tags, new Dictionary<PlayReq, int>(), Array.Empty<string>(), Array.Empty<Tag>(), preserveText: true)
        {
            Power = power,
            Implemented = true
        };
        byCardId[id] = card;
    }

    private static Card EnsureCard(ConcurrentDictionary<string, Card> byCardId, ConcurrentDictionary<int, Card> byDbfId,
        string cardId, int dbfId, string name, CardType cardType, int cost, int atk, int hp,
        CardClass cardClass, Race race, bool battlecry = false, bool taunt = false, bool deathrattle = false,
        bool collectible = true, int spellSchool = 0, Rarity rarity = Rarity.INVALID, int unholyRunes = 0,
        bool affectedBySpellPower = false)
    {
        if (!byCardId.TryGetValue(cardId, out var card))
        {
            if (Cards.TryGetBuiltIn(cardId, out var builtIn) && !builtIn.Implemented)
            {
                card = builtIn.Clone();
            }
            else
            {
                var tags = new List<Tag>
                {
                    new(GameTag.CARDNAME, name),
                    new(GameTag.CARDTYPE, (int)cardType),
                    new(GameTag.COST, cost),
                    new(GameTag.CLASS, (int)cardClass)
                };
                if (collectible)
                    tags.Add(new Tag(GameTag.COLLECTIBLE, 1));
                if (cardType == CardType.MINION)
                {
                    tags.Add(new Tag(GameTag.ATK, atk));
                    tags.Add(new Tag(GameTag.HEALTH, hp));
                }
                if (race != Race.INVALID)
                    tags.Add(new Tag(GameTag.CARDRACE, (int)race));
                if (battlecry)
                    tags.Add(new Tag(GameTag.BATTLECRY, 1));
                if (taunt)
                    tags.Add(new Tag(GameTag.TAUNT, 1));
                if (deathrattle)
                    tags.Add(new Tag(GameTag.DEATHRATTLE, 1));
                if (spellSchool > 0)
                    tags.Add(new Tag(GameTag.SPELL_SCHOOL, spellSchool));
                if (rarity != Rarity.INVALID)
                    tags.Add(new Tag(GameTag.RARITY, (int)rarity));
                if (unholyRunes > 0)
                    tags.Add(new Tag(GameTag.COST_UNHOLY, unholyRunes));
                if (affectedBySpellPower)
                    tags.Add(new Tag(GameTag.AFFECTED_BY_SPELL_POWER, 1));
                card = new Card(cardId, dbfId, tags.ToArray(), new Dictionary<PlayReq, int>(),
                    Array.Empty<string>(), Array.Empty<Tag>(), preserveText: true);
            }
            byCardId[cardId] = card;
        }
        // Backfill critical gameplay tags even when card came from overlay metadata or built-in stubs.
        if (battlecry && card[GameTag.BATTLECRY] <= 0)
            card.Tags[GameTag.BATTLECRY] = 1;
        if (taunt && card[GameTag.TAUNT] <= 0)
            card.Tags[GameTag.TAUNT] = 1;
        if (deathrattle && card[GameTag.DEATHRATTLE] <= 0)
            card.Tags[GameTag.DEATHRATTLE] = 1;
        if (spellSchool > 0 && card[GameTag.SPELL_SCHOOL] <= 0)
            card.Tags[GameTag.SPELL_SCHOOL] = spellSchool;
        if (rarity != Rarity.INVALID && card[GameTag.RARITY] <= 0)
            card.Tags[GameTag.RARITY] = (int)rarity;
        if (unholyRunes > 0 && card[GameTag.COST_UNHOLY] <= 0)
            card.Tags[GameTag.COST_UNHOLY] = unholyRunes;
        if (affectedBySpellPower && card[GameTag.AFFECTED_BY_SPELL_POWER] <= 0)
            card.Tags[GameTag.AFFECTED_BY_SPELL_POWER] = 1;

        if (card.AssetId > 0)
            byDbfId[card.AssetId] = card;
        else if (dbfId > 0)
            byDbfId.TryAdd(dbfId, card);
        return card;
    }
}

internal static partial class TurnValueExperiment
{
    public static int WildCardsVerify(string[] args)
    {
        static void Assert(bool cond, string msg)
        {
            if (!cond) throw new InvalidOperationException("wild-cards-verify failed: " + msg);
        }

        WildMetadataRegistry.Initialize();
        try
        {
            var meta = ExperimentMeta.Load("black-empire");

            // 1. Verify "不是海盗战" 30/30 Implemented == true and 0 MetadataOnly.
            const string notPirateCode = "AAEBAYwWBvsPkbwCwLkD69YHstgHq+AHDOmwA6S2A6+gBL7iBLqlBvyoBq3FBqbgB6fgB6jgB6ngB/vgBwAA";
            var notPirateDeck = ImportedDeck.Parse("不是海盗战", notPirateCode, meta, allowWild: true);
            Assert(notPirateDeck.Main.Length == 30, $"expected 30 cards, got {notPirateDeck.Main.Length}");
            var metaOnlyCards = notPirateDeck.Main.Where(c => !c.Implemented || WildMetadataRegistry.IsMetadataOnly(c)).ToArray();
            Assert(metaOnlyCards.Length == 0,
                $"不是海盗战 still has unimplemented/MetadataOnly cards: {string.Join(", ", metaOnlyCards.Select(c => c.Id))}");

            // 2. Unit test: YOD_022 + REV_332 combo (and YOD_022 does not trigger on self-play).
            {
                var game = CreateSandboxGame(seed: 101);
                var p1 = game.Player1;
                var p2 = game.Player2;
                p1.BaseMana = 10; p1.UsedMana = 0;
                var yod = AddHand(p1, "YOD_022");
                var rev = SummonMinion(p1, "REV_332");
                var enemy = SummonMinion(p2, "CS2_182"); // 4/5 Yeti
                var handMinion1 = (Minion)AddHand(p1, "CAP_107"); // 3/1 minion
                var handMinion2 = (Minion)AddHand(p1, "CS2_182"); // 4/5 non-Pirate minion
                var handSpell = AddHand(p1, "BT_124");    // spell, must stay unbuffed
                var extraPlay = AddHand(p1, "CS2_188");   // 1-mana 1/1 Abusive Sergeant

                // Play YOD_022: must NOT damage on its own play.
                PlayFromHand(game, p1, yod, target: null);
                var yodBoard = p1.BoardZone.First(m => m.Card.Id == "YOD_022");
                Assert(yodBoard.Health == 3 && rev.Health == 4 && enemy.Health == 5,
                    $"YOD_022 triggered on itself: yod={yodBoard.Health}, rev={rev.Health}, enemy={enemy.Health}");
                Assert(handMinion1.AttackDamage == 3 && handMinion1.Health == 1,
                    "hand minion buffed before any damage");

                // Clone before playing extraPlay to verify deterministic RNG across clones.
                var clone = game.CloneExact();

                // Play extraPlay (CS2_188, 2/1): YOD_022 deals 1 dmg to ALL minions (kills CS2_188; hurts yod, rev, enemy).
                PlayFromHand(game, p1, extraPlay, target: yodBoard);
                Assert(yodBoard.Health == 2, $"YOD_022 self-damage expected 2 HP, got {yodBoard.Health}");
                Assert(rev.Health == 3, $"REV_332 expected 3 HP, got {rev.Health}");
                Assert(enemy.Health == 4, $"Enemy Yeti expected 4 HP, got {enemy.Health}");
                Assert(p1.BoardZone.Count == 2,
                    $"CS2_188 (1 HP) should have died from YOD_022, board={p1.BoardZone.Count}");

                // 3 friendly minions took 1 damage (yodBoard, rev, extraPlay) -> 3 procs of +1/+1 in hand.
                int totalAtkBuff = (handMinion1.AttackDamage - 3) + (handMinion2.AttackDamage - 4);
                int totalHpBuff = (handMinion1.Health - 1) + (handMinion2.Health - 5);
                Assert(totalAtkBuff == 3 && totalHpBuff == 3,
                    $"REV_332 expected +3/+3 total hand buff, got +{totalAtkBuff}/+{totalHpBuff}");
                Assert(handSpell.Card.Type == CardType.SPELL, "handSpell altered");

                // Verify clone picks the exact same deterministic buff distribution.
                var cP1 = clone.Player1;
                var cPlay = cP1.HandZone.First(x => x.Id == extraPlay.Id);
                var cYod = cP1.BoardZone.First(x => x.Id == yodBoard.Id);
                PlayFromHand(clone, cP1, cPlay, target: cYod);
                var cH1 = (Minion)cP1.HandZone.First(x => x.Id == handMinion1.Id);
                var cH2 = (Minion)cP1.HandZone.First(x => x.Id == handMinion2.Id);
                Assert(cH1.AttackDamage == handMinion1.AttackDamage && cH2.AttackDamage == handMinion2.AttackDamage,
                    "REV_332 RNG diverged across identical CloneExact branches");
            }

            // 3. Unit test: TOY_518 + CFM_637 (Patches) + DRG_056 (Parachute Brigand).
            {
                var game = CreateSandboxGame(seed: 202);
                var p1 = game.Player1;
                var p2 = game.Player2;
                p1.BaseMana = 10; p1.UsedMana = 0;
                p2.BaseMana = 10; p2.UsedMana = 0;

                var toy = AddHand(p1, "TOY_518");
                PlayFromHand(game, p1, toy);
                var toyBoard = p1.BoardZone.First(m => m.Card.Id == "TOY_518");
                Assert(toyBoard.AttackDamage == 1, $"TOY_518 buffed itself on play: atk={toyBoard.AttackDamage}");

                var patches = (Minion)AddDeck(p1, "CFM_637");
                var brigand = (Minion)AddHand(p1, "DRG_056");
                var pirate = (Minion)AddHand(p1, "CS2_146"); // 2/1 Southsea Deckhand
                PlayFromHand(game, p1, pirate);

                Assert(p1.BoardZone.Count == 4, $"expected 4 minions (TOY_518, Patches, Deckhand, Brigand), got {p1.BoardZone.Count}");
                Assert(patches.Zone == p1.BoardZone && patches.AttackDamage == 2,
                    $"Patches expected on board with 2 ATK, zone={patches.Zone?.Type}, atk={patches.AttackDamage}");
                Assert(brigand.Zone == p1.BoardZone && brigand.AttackDamage == 3,
                    $"DRG_056 expected on board with 3 ATK, zone={brigand.Zone?.Type}, atk={brigand.AttackDamage}");
                Assert(pirate.AttackDamage == 3, $"CS2_146 expected 3 ATK, got {pirate.AttackDamage}");
                Assert(toyBoard.AttackDamage == 1, $"TOY_518 should stay 1 ATK, got {toyBoard.AttackDamage}");

                // Enemy playing a Pirate must NOT be buffed by P1's TOY_518.
                var enemyPirate = (Minion)AddHand(p2, "CS2_146");
                game.CurrentPlayer = p2;
                p2.UsedMana = 0;
                PlayFromHand(game, p2, enemyPirate);
                Assert(enemyPirate.AttackDamage == 2, $"Enemy pirate buffed by P1 TOY_518: atk={enemyPirate.AttackDamage}");
            }

            // 4. Unit test: CS3_008 (Bloodsail Deckhand) discount, consumption, stacking, and CloneExact isolation.
            {
                var game = CreateSandboxGame(seed: 303);
                var p1 = game.Player1;
                var p2 = game.Player2;
                p1.BaseMana = 10; p1.UsedMana = 0;
                p2.BaseMana = 10; p2.UsedMana = 0;

                var deckhand1 = AddHand(p1, "CS3_008");
                var deckhand2 = AddHand(p1, "CS3_008");
                var axe1 = AddHand(p1, "CS2_106"); // cost 3
                var axe2 = AddHand(p1, "CS2_106"); // cost 3
                Assert(axe1.Cost == 3 && axe2.Cost == 3, $"expected base axe cost 3, got {axe1.Cost}");

                PlayFromHand(game, p1, deckhand1);
                Assert(axe1.Cost == 2 && axe2.Cost == 2, $"expected discounted axe cost 2, got {axe1.Cost}, {axe2.Cost}");

                // Opponent playing a weapon must NOT consume P1's discount.
                var enemyAxe = AddHand(p2, "CS2_106");
                game.CurrentPlayer = p2;
                PlayFromHand(game, p2, enemyAxe);
                Assert(axe1.Cost == 2 && axe2.Cost == 2, "Enemy weapon consumed P1 CS3_008 discount");
                game.CurrentPlayer = p1;
                p1.UsedMana = 0;

                // CloneExact isolation test: Branch A plays axe1; Branch B plays deckhand2.
                var branchA = game.CloneExact();
                var branchB = game.CloneExact();

                var aP1 = branchA.Player1;
                var aAxe1 = aP1.HandZone.First(x => x.Id == axe1.Id);
                var aAxe2 = aP1.HandZone.First(x => x.Id == axe2.Id);
                int manaBefore = aP1.RemainingMana;
                PlayFromHand(branchA, aP1, aAxe1);
                Assert(manaBefore - aP1.RemainingMana == 2, $"Branch A spent {manaBefore - aP1.RemainingMana} instead of 2");
                Assert(aAxe2.Cost == 3, $"Branch A second axe cost should revert to 3, got {aAxe2.Cost}");

                var bP1 = branchB.Player1;
                var bDeckhand2 = bP1.HandZone.First(x => x.Id == deckhand2.Id);
                var bAxe1 = bP1.HandZone.First(x => x.Id == axe1.Id);
                var bAxe2 = bP1.HandZone.First(x => x.Id == axe2.Id);
                PlayFromHand(branchB, bP1, bDeckhand2);
                Assert(bAxe1.Cost == 1 && bAxe2.Cost == 1, $"Branch B stacked discount expected cost 1, got {bAxe1.Cost}");
                Assert(aAxe2.Cost == 3, "Branch B contaminated Branch A weapon cost");
                PlayFromHand(branchB, bP1, bAxe1);
                Assert(bAxe2.Cost == 3, $"Branch B second axe cost should revert to 3 after consuming both stacks, got {bAxe2.Cost}");
            }

            // 5. Unit test: BT_124 (Corsair Cache) draws weapon with +1/+1, equipped stats +1/+1, empty deck safe.
            {
                var game = CreateSandboxGame(seed: 404);
                var p1 = game.Player1;
                p1.BaseMana = 10; p1.UsedMana = 0;
                AddDeck(p1, "CS2_182");
                var axe = AddDeck(p1, "CS2_106"); // 3/2 weapon
                var cache1 = AddHand(p1, "BT_124");
                var cache2 = AddHand(p1, "BT_124");

                PlayFromHand(game, p1, cache1);
                Assert(axe.Zone == p1.HandZone, "BT_124 did not draw CS2_106 to hand");
                Assert(axe[GameTag.ATK] == 4 && axe[GameTag.DURABILITY] == 3,
                    $"BT_124 buff failed in hand: atk={axe[GameTag.ATK]}, dur={axe[GameTag.DURABILITY]}");

                PlayFromHand(game, p1, axe);
                Assert(p1.Hero.Weapon != null && p1.Hero.Weapon.AttackDamage == 4 && p1.Hero.Weapon.Durability == 3,
                    $"Equipped weapon stats wrong: atk={p1.Hero.Weapon?.AttackDamage}, dur={p1.Hero.Weapon?.Durability}");

                // Cast second BT_124 with no weapons left in deck: must not crash or cause fatigue.
                int hpBefore = p1.Hero.Health;
                PlayFromHand(game, p1, cache2);
                Assert(p1.Hero.Health == hpBefore && p1[GameTag.FATIGUE] == 0,
                    "BT_124 with no weapons caused fatigue or damage");
            }

            // 6. Unit test: VAC_938 (Hozen Roughhouser) buffs other attacking friendly Pirate BEFORE damage; self does not trigger.
            {
                var game = CreateSandboxGame(seed: 505);
                var p1 = game.Player1;
                var p2 = game.Player2;
                var vac = SummonMinion(p1, "VAC_938");     // 2/4 Pirate
                var deckhand = SummonMinion(p1, "CS2_146"); // 2/1 Pirate
                vac.IsExhausted = false;
                deckhand.IsExhausted = false;

                int hp0 = p2.Hero.Health;
                AttackTarget(game, p1, deckhand, p2.Hero);
                Assert(deckhand.AttackDamage == 3 && deckhand.Health == 2,
                    $"VAC_938 did not buff attacking Pirate +1/+1: {deckhand.AttackDamage}/{deckhand.Health}");
                Assert(hp0 - p2.Hero.Health == 3,
                    $"Attack damage should reflect pre-combat +1 ATK (expected 3, got {hp0 - p2.Hero.Health})");

                int hp1 = p2.Hero.Health;
                AttackTarget(game, p1, vac, p2.Hero);
                Assert(vac.AttackDamage == 2 && vac.Health == 4,
                    $"VAC_938 buffed itself on attack: {vac.AttackDamage}/{vac.Health}");
                Assert(hp1 - p2.Hero.Health == 2,
                    $"VAC_938 self-attack damage expected 2, got {hp1 - p2.Hero.Health}");
            }

            // 7. Unit test: VAC_940 (Party Fiend) summons two 1/1 Felbeasts and deals 3 damage to own hero (even on full board).
            {
                var game = CreateSandboxGame(seed: 606);
                var p1 = game.Player1;
                p1.BaseMana = 10; p1.UsedMana = 0;
                int hp0 = p1.Hero.Health;
                var fiend = AddHand(p1, "VAC_940");
                PlayFromHand(game, p1, fiend);

                Assert(p1.BoardZone.Count == 3, $"VAC_940 expected 3 minions on board, got {p1.BoardZone.Count}");
                var felbeasts = p1.BoardZone.Where(m => m.Card.Id == "VAC_940t").ToArray();
                Assert(felbeasts.Length == 2 && felbeasts.All(m => m.AttackDamage == 1 && m.Health == 1 && m.IsRace(Race.DEMON)),
                    $"VAC_940t Felbeasts invalid: count={felbeasts.Length}");
                Assert(hp0 - p1.Hero.Health == 3, $"VAC_940 expected 3 self-damage, got {hp0 - p1.Hero.Health}");

                // Full-board edge case: 6 minions already on board -> 0 Felbeasts summoned, still deals 3 damage to hero.
                while (p1.BoardZone.Count < 6)
                    SummonMinion(p1, "CS2_182");
                int hp1 = p1.Hero.Health;
                var fiend2 = AddHand(p1, "VAC_940");
                PlayFromHand(game, p1, fiend2);
                Assert(p1.BoardZone.Count == 7, $"expected full 7-minion board, got {p1.BoardZone.Count}");
                Assert(hp1 - p1.Hero.Health == 3, $"VAC_940 on full board skipped hero damage: {hp1 - p1.Hero.Health}");
            }

            // 8. Unit test: DMF_119 + RLK_532 + SCH_147 + BT_300 + RLK_534 + CloneExact isolation.
            {
                // 8a. DMF_119 discards lowest Cost card (SCH_147, cost 2), triggering SCH_147 spiders, then buffs friendly minions +1/+1.
                var game = CreateSandboxGame(seed: 707);
                var p1 = game.Player1;
                var p2 = game.Player2;
                p1.BaseMana = 10; p1.UsedMana = 0;
                var existing = SummonMinion(p1, "CS2_182"); // 4/5
                var eggHand = AddHand(p1, "SCH_147");       // cost 2 (lowest)
                var highHand = AddHand(p1, "BT_300");       // cost 6 (must stay in hand)
                var whispers = AddHand(p1, "DMF_119");      // cost 1
                long dmfRngBefore = GetRngDrawCount(game);
                PlayFromHand(game, p1, whispers);
                Assert(GetRngDrawCount(game) == dmfRngBefore,
                    $"DMF_119 with unique lowest-cost card consumed RNG: {GetRngDrawCount(game) - dmfRngBefore}");

                Assert(eggHand.Zone == p1.GraveyardZone, $"DMF_119 did not discard lowest-cost SCH_147: zone={eggHand.Zone?.Type}");
                Assert(highHand.Zone == p1.HandZone, $"DMF_119 discarded higher-cost BT_300: zone={highHand.Zone?.Type}");
                Assert(existing.AttackDamage == 5 && existing.Health == 6,
                    $"DMF_119 did not buff existing minion +1/+1: {existing.AttackDamage}/{existing.Health}");
                var spiders = p1.BoardZone.Where(m => m.Card.Id == "SCH_147t").ToArray();
                Assert(spiders.Length == 2 && spiders.All(s => s.IsRace(Race.BEAST) && s.AttackDamage == 3 && s.Health == 2),
                    $"SCH_147 discard spiders wrong: count={spiders.Length}");

                // Empty-hand DMF_119 still buffs friendly minions safely.
                var whispers2 = AddHand(p1, "DMF_119");
                p1.HandZone.Remove(highHand);
                PlayFromHand(game, p1, whispers2);
                Assert(existing.AttackDamage == 6 && existing.Health == 7,
                    $"Empty-hand DMF_119 did not buff minion: {existing.AttackDamage}/{existing.Health}");

                // 8b. SCH_147 played onto board & killed triggers Deathrattle summoning two 2/1 Spiders.
                var gameEgg = CreateSandboxGame(seed: 708);
                var ep1 = gameEgg.Player1;
                var ep2 = gameEgg.Player2;
                ep1.BaseMana = 10; ep1.UsedMana = 0;
                var eggPlay = AddHand(ep1, "SCH_147");
                PlayFromHand(gameEgg, ep1, eggPlay);
                var eggBoard = ep1.BoardZone.Single(m => m.Card.Id == "SCH_147");
                Assert(eggBoard.Card.Deathrattle && eggBoard.AttackDamage == 0 && eggBoard.Health == 2,
                    "SCH_147 board stats/Deathrattle tag mismatch");
                var enemyAttacker = SummonMinion(ep2, "CS2_182");
                enemyAttacker.IsExhausted = false;
                gameEgg.CurrentPlayer = ep2;
                AttackTarget(gameEgg, ep2, enemyAttacker, eggBoard);
                Assert(eggBoard.Zone == ep1.GraveyardZone, "SCH_147 did not die");
                var drSpiders = ep1.BoardZone.Where(m => m.Card.Id == "SCH_147t").ToArray();
                Assert(drSpiders.Length == 2 && drSpiders.All(s => s.AttackDamage == 2 && s.Health == 1),
                    $"SCH_147 board Deathrattle spiders mismatch: count={drSpiders.Length}");

                // 8c. RLK_532 (Walking Dead) discarded from hand summons 2/5 Taunt Undead; enemy discard does not.
                var gameWd = CreateSandboxGame(seed: 709);
                var wp1 = gameWd.Player1;
                var wp2 = gameWd.Player2;
                wp1.BaseMana = 10; wp1.UsedMana = 0;
                var wd = AddHand(wp1, "RLK_532"); // cost 3
                var w = AddHand(wp1, "DMF_119");
                PlayFromHand(gameWd, wp1, w);
                Assert(wp1.BoardZone.Count == 1 && wp1.BoardZone[0].Card.Id == "RLK_532",
                    $"RLK_532 was not summoned on discard: count={wp1.BoardZone.Count}");
                var wdBoard = wp1.BoardZone[0];
                Assert(wdBoard.HasTaunt && wdBoard.Card.ATK == 2 && wdBoard.Card.Health == 5 &&
                    wdBoard.AttackDamage == 3 && wdBoard.Health == 6 && wdBoard.IsRace(Race.UNDEAD),
                    $"RLK_532 stats/taunt/race mismatch: {wdBoard.AttackDamage}/{wdBoard.Health}, taunt={wdBoard.HasTaunt}");
                // Enemy discard must not summon P1's RLK_532 still in hand.
                var wd2 = AddHand(wp1, "RLK_532");
                var enemyW = AddHand(wp2, "DMF_119");
                var enemyDummy = AddHand(wp2, "CS2_182");
                gameWd.CurrentPlayer = wp2;
                wp2.BaseMana = 10; wp2.UsedMana = 0;
                PlayFromHand(gameWd, wp2, enemyW);
                Assert(wd2.Zone == wp1.HandZone && wp1.BoardZone.Count == 1,
                    "Enemy discard affected P1 RLK_532 in hand");

                // 8d. BT_300 (Hand of Gul'dan) draws 3 when played AND draws 3 when discarded.
                var gameHg = CreateSandboxGame(seed: 710);
                var hp1 = gameHg.Player1;
                hp1.BaseMana = 10; hp1.UsedMana = 0;
                for (int k = 0; k < 7; k++) AddDeck(hp1, "CS2_182");
                var hgPlay = AddHand(hp1, "BT_300");
                PlayFromHand(gameHg, hp1, hgPlay);
                Assert(hp1.HandZone.Count == 3 && hp1.DeckZone.Count == 4,
                    $"BT_300 play draw mismatch: hand={hp1.HandZone.Count}, deck={hp1.DeckZone.Count}");
                // Clear hand, keep BT_300 (cost 6, lowest) and a cost-7 card so DMF_119 discards BT_300.
                // Put only BT_300 (cost 6) and a cost-7 card in hand, then cast DMF_119 -> discards lowest (BT_300)!
                foreach (var c in hp1.HandZone.ToArray()) hp1.HandZone.Remove(c);
                var hgDisc = AddHand(hp1, "BT_300");   // cost 6 (lowest)
                var cost7 = AddHand(hp1, "CS2_222");   // Stormwind Champion, cost 7
                var dw = AddHand(hp1, "DMF_119");
                PlayFromHand(gameHg, hp1, dw);
                Assert(hgDisc.Zone == hp1.GraveyardZone && cost7.Zone == hp1.HandZone,
                    "DMF_119 did not discard BT_300");
                Assert(hp1.HandZone.Count == 4 && hp1.DeckZone.Count == 1,
                    $"BT_300 discard draw mismatch: hand={hp1.HandZone.Count}, deck={hp1.DeckZone.Count}");

                // 8e. RLK_534 (Soul Barrage): both play and discard receive Spell Damage bonus; CloneExact RNG identical.
                Assert(Cards.FromId("RLK_534")[GameTag.AFFECTED_BY_SPELL_POWER] == 1,
                    "RLK_534 missing AFFECTED_BY_SPELL_POWER == 1");
                var gameSb = CreateSandboxGame(seed: 711);
                var sp1 = gameSb.Player1;
                var sp2 = gameSb.Player2;
                sp1.BaseMana = 10; sp1.UsedMana = 0;

                // Discard without Spell Damage deals 5 split damage.
                var sbNoSdDisc = AddHand(sp1, "RLK_534"); // cost 4 (lowest)
                var sbNoSdWhispers = AddHand(sp1, "DMF_119");
                int enemyHpNoSd = sp2.Hero.Health;
                PlayFromHand(gameSb, sp1, sbNoSdWhispers);
                Assert(sbNoSdDisc.Zone == sp1.GraveyardZone && enemyHpNoSd - sp2.Hero.Health == 5,
                    $"RLK_534 discard without Spell Damage expected 5 damage, got {enemyHpNoSd - sp2.Hero.Health}");

                // Play with Spell Damage +1 deals 6 damage.
                SummonMinion(sp1, "EX1_012"); // Bloodmage Thalnos (Spell Damage +1)
                var sbPlay = AddHand(sp1, "RLK_534");
                int enemyHp0 = sp2.Hero.Health;
                PlayFromHand(gameSb, sp1, sbPlay);
                Assert(enemyHp0 - sp2.Hero.Health == 6,
                    $"RLK_534 play with Spell Damage +1 expected 6 total damage, got {enemyHp0 - sp2.Hero.Health}");

                // Discard with Spell Damage +1 deals 6 split damage and CloneExact RNG stays identical.
                var sbDisc = AddHand(sp1, "RLK_534"); // cost 4 (lowest)
                var sbWhispers = AddHand(sp1, "DMF_119");
                var enemyYeti = SummonMinion(sp2, "CS2_182"); // 4/5
                var sbClone = gameSb.CloneExact();

                int heroBefore = sp2.Hero.Health;
                int yetiBefore = enemyYeti.Health;
                PlayFromHand(gameSb, sp1, sbWhispers);
                int totalSplitDmg = (heroBefore - sp2.Hero.Health) + (yetiBefore - enemyYeti.Health);
                Assert(sbDisc.Zone == sp1.GraveyardZone && totalSplitDmg == 6,
                    $"RLK_534 discard with Spell Damage +1 expected 6 split damage, got {totalSplitDmg}, zone={sbDisc.Zone?.Type}");

                var cSp1 = sbClone.Player1;
                var cSp2 = sbClone.Player2;
                var cWhispers = cSp1.HandZone.First(x => x.Id == sbWhispers.Id);
                PlayFromHand(sbClone, cSp1, cWhispers);
                var cYeti = cSp2.BoardZone.First(m => m.Id == enemyYeti.Id);
                Assert(cSp2.Hero.Health == sp2.Hero.Health && cYeti.Health == enemyYeti.Health,
                    "RLK_534 discard RNG diverged across CloneExact branches");
            }

            // 9. Unit test: ULD_163 (Expired Merchant) discards highest-cost card, Deathrattle adds 2 copies, CloneExact isolated.
            {
                var game = CreateSandboxGame(seed: 808);
                var p1 = game.Player1;
                var p2 = game.Player2;
                p1.BaseMana = 10; p1.UsedMana = 0;
                var lowCard = AddHand(p1, "CS2_188");  // cost 1
                var highCard = AddHand(p1, "BT_300");  // cost 6 (highest)
                var merch = AddHand(p1, "ULD_163");    // cost 2
                long merchRngBefore = GetRngDrawCount(game);
                PlayFromHand(game, p1, merch);
                Assert(GetRngDrawCount(game) == merchRngBefore,
                    $"ULD_163 with unique highest-cost card consumed RNG: {GetRngDrawCount(game) - merchRngBefore}");

                Assert(highCard.Zone == p1.GraveyardZone && lowCard.Zone == p1.HandZone,
                    $"ULD_163 did not discard highest-cost card: high={highCard.Zone?.Type}, low={lowCard.Zone?.Type}");
                // Note: discarding BT_300 also triggered BT_300 draw (0 cards since deck empty).
                var merchBoard = p1.BoardZone.Single(m => m.Card.Id == "ULD_163");

                var clone = game.CloneExact();
                // Branch A: kill ULD_163 -> adds 2 copies of BT_300 to P1 hand.
                var enemy = SummonMinion(p2, "CS2_182");
                enemy.IsExhausted = false;
                game.CurrentPlayer = p2;
                AttackTarget(game, p2, enemy, merchBoard);
                Assert(merchBoard.Zone == p1.GraveyardZone, "ULD_163 did not die");
                Assert(p1.HandZone.Count(c => c.Card.Id == "BT_300") == 2,
                    $"ULD_163 Deathrattle expected 2 copies of BT_300, got {p1.HandZone.Count(c => c.Card.Id == "BT_300")}");

                // Clone B must remain untouched (0 copies of BT_300 in hand while ULD_163 is alive).
                Assert(clone.Player1.BoardZone.Any(m => m.Card.Id == "ULD_163") &&
                    clone.Player1.HandZone.Count(c => c.Card.Id == "BT_300") == 0,
                    "ULD_163 Deathrattle contaminated CloneExact branch");

                // Null/invalid AssetId safety: zero/negative AssetId is not stored in slot, and unknown AssetId in Deathrattle does not crash.
                var safeGame = CreateSandboxGame(seed: 809);
                var sp1 = safeGame.Player1;
                var sp2 = safeGame.Player2;
                sp1.BaseMana = 10; sp1.UsedMana = 0;
                var zeroAssetCard = WildMetadataRegistry.CreateFallbackMetadataOnly("WILD_ZERO_ASSET_TEST", CardType.MINION, dbfId: 0);
                Entity.FromCard(sp1, zeroAssetCard, new EntityData { [GameTag.ZONE] = (int)Zone.HAND }, sp1.HandZone);
                var safeMerch = AddHand(sp1, "ULD_163");
                PlayFromHand(safeGame, sp1, safeMerch);
                var safeBoard = sp1.BoardZone.Single(m => m.Card.Id == "ULD_163");
                Assert(safeBoard[GameTag.TAG_SCRIPT_DATA_NUM_1] == 0 && safeBoard[GameTag.TAG_SCRIPT_DATA_NUM_2] == 0,
                    "ULD_163 stored non-positive AssetId into TAG_SCRIPT_DATA_NUM");
                safeBoard[GameTag.TAG_SCRIPT_DATA_NUM_1] = 999_999_999; // non-existent AssetId -> Cards.FromAssetId returns null
                var safeEnemy = SummonMinion(sp2, "CS2_182");
                safeEnemy.IsExhausted = false;
                safeGame.CurrentPlayer = sp2;
                AttackTarget(safeGame, sp2, safeEnemy, safeBoard);
                Assert(safeBoard.Zone == sp1.GraveyardZone && sp1.HandZone.Count == 0,
                    "ULD_163 Deathrattle with invalid AssetId failed or added unexpected cards");
            }

            // 10. Unit test: LEG_RLK_744 (Stitched Giant) Corpse spent discount, 0-mana clamp, CloneExact isolation.
            {
                var legCard = Cards.FromId("LEG_RLK_744");
                var origCard = Cards.FromId("RLK_744");
                Assert(legCard[GameTag.COST_UNHOLY] == 1 && origCard[GameTag.COST_UNHOLY] == 1,
                    $"Stitched Giant COST_UNHOLY mismatch: LEG={legCard[GameTag.COST_UNHOLY]}, RLK={origCard[GameTag.COST_UNHOLY]}");
                var game = CreateSandboxGame(seed: 909, heroClass: CardClass.DEATHKNIGHT, enableCorpses: true);
                var p1 = game.Player1;
                p1.BaseMana = 10; p1.UsedMana = 0;
                p1[GameTag.CORPSES] = 15;
                var giant = AddHand(p1, "LEG_RLK_744");
                var giant2 = AddHand(p1, "LEG_RLK_744");
                Assert(giant.Cost == 9, $"LEG_RLK_744 base cost expected 9, got {giant.Cost}");

                // Play RLK_707 (Grave Strength) which spends 5 Corpses -> giant cost drops from 9 to 4.
                SummonMinion(p1, "CS2_182");
                var graveStrength = AddHand(p1, "RLK_707");
                PlayFromHand(game, p1, graveStrength);
                Assert(p1[GameTag.CORPSES_SPENT_THIS_GAME] == 5,
                    $"Expected 5 corpses spent, got {p1[GameTag.CORPSES_SPENT_THIS_GAME]}");
                Assert(giant.Cost == 4 && giant2.Cost == 4,
                    $"LEG_RLK_744 expected cost 4 after 5 corpses spent, got {giant.Cost}");

                // CloneExact isolation: Branch A spends 6 more corpses (total 11 -> clamped at 0), Branch B spends none (stays 4).
                var branchA = game.CloneExact();
                var branchB = game.CloneExact();

                var aP1 = branchA.Player1;
                var aGiant = aP1.HandZone.First(x => x.Id == giant.Id);
                Assert(CorpseRules.TrySpend(aP1, 6), "Branch A failed to spend 6 corpses");
                branchA.DeathProcessingAndAuraUpdate();
                Assert(aGiant.Cost == 0, $"Branch A LEG_RLK_744 expected clamped cost 0 after 11 corpses spent, got {aGiant.Cost}");

                var bGiant = branchB.Player1.HandZone.First(x => x.Id == giant.Id);
                Assert(bGiant.Cost == 4, $"Branch B LEG_RLK_744 contaminated by Branch A: cost={bGiant.Cost}");

                // Branch A can actually play the 0-cost 8/8 Stitched Giant with 0 mana remaining.
                aP1.UsedMana = aP1.BaseMana;
                PlayFromHand(branchA, aP1, aGiant);
                var giantBoard = aP1.BoardZone.Single(m => m.Card.Id == "LEG_RLK_744");
                Assert(giantBoard.AttackDamage == 8 && giantBoard.Health == 8 && giantBoard.IsRace(Race.UNDEAD),
                    $"LEG_RLK_744 board stats/race mismatch: {giantBoard.AttackDamage}/{giantBoard.Health}");
            }

            // 11. Verify wild-decks-mvp.json & wild-decks-close.json 100% Implemented + 100-game Fuzz with 100 CloneExact checks.
            var mvpPath = V7Path("wild-decks-mvp.json");
            Assert(File.Exists(mvpPath), $"missing {mvpPath}");
            var mvpDecks = LabReadDecks("all", meta, mvpPath, allowWild: true);
            Assert(mvpDecks.Length >= 15, $"expected >=15 decks in wild-decks-mvp.json, got {mvpDecks.Length}");
            foreach (var d in mvpDecks)
            {
                var unimpl = d.Main.Where(c => !c.Implemented || WildMetadataRegistry.IsMetadataOnly(c)).ToArray();
                Assert(unimpl.Length == 0, $"MVP Deck {d.Label} has unimplemented/MetadataOnly cards: {string.Join(",", unimpl.Select(c => c.Id))}");
            }

            var closePath = V7Path("wild-decks-close.json");
            Assert(File.Exists(closePath), $"missing {closePath}");
            var closeDecks = LabReadDecks("all", meta, closePath, allowWild: true);
            Assert(closeDecks.Length == 8, $"expected 8 decks in wild-decks-close.json, got {closeDecks.Length}");
            Assert(closeDecks.All(d => d.Label != "经典海盗战" && d.Label != "狂野打脸萨"),
                "wild-decks-close.json must exclude 经典海盗战 and 狂野打脸萨");
            foreach (string required in new[] { "不是海盗战", "狂野弃牌术", "残骸DK", "海盗战", "动物园术", "恩佐斯机械猎", "防战", "随从萨" })
            {
                var found = closeDecks.FirstOrDefault(d => d.Label == required);
                Assert(found != null && found.Main.Length == 30, $"wild-decks-close.json missing 30-card deck {required}");
            }
            foreach (var d in closeDecks)
            {
                var unimpl = d.Main.Where(c => !c.Implemented || WildMetadataRegistry.IsMetadataOnly(c)).ToArray();
                Assert(unimpl.Length == 0, $"Close Deck {d.Label} has unimplemented/MetadataOnly cards: {string.Join(",", unimpl.Select(c => c.Id))}");
            }

            var primaryDeck = closeDecks.First(d => d.Label == "不是海盗战");
            var closeOpponents = closeDecks.Where(d => d.Label != "不是海盗战").ToArray();
            var discardWarlock = closeDecks.First(d => d.Label == "狂野弃牌术");
            var corpseDk = closeDecks.First(d => d.Label == "残骸DK");
            int fuzzGames = 100;
            int clonesChecked = 0;
            for (int i = 0; i < fuzzGames; i++)
            {
                ImportedDeck d1, d2;
                int seat = (i % 2) + 1;
                if (i < 70)
                {
                    var opp = closeOpponents[i % closeOpponents.Length];
                    (d1, d2) = seat == 1 ? (primaryDeck, opp) : (opp, primaryDeck);
                }
                else
                {
                    // Cross-matchups starring 狂野弃牌术 and 残骸DK against each other and the close pool.
                    var a = (i % 3 == 0) ? discardWarlock : (i % 3 == 1) ? corpseDk : closeDecks[i % closeDecks.Length];
                    var b = (i % 3 == 0) ? corpseDk : closeDecks[(i + 2) % closeDecks.Length];
                    if (a.Label == b.Label) b = primaryDeck;
                    (d1, d2) = seat == 1 ? (a, b) : (b, a);
                }
                var game = ImportedDeck.CreateGame(d1, d2, 9_000_000 + i, meta);
                var rng = new Random(77000 + i);
                int steps = 0;
                bool clonedThisGame = false;
                while (game.State != State.COMPLETE)
                {
                    if (++steps > 8000 || game.Turn > 90)
                        throw new InvalidOperationException($"Fuzz game {i} ({d1.Label} vs {d2.Label}) exceeded step/turn cap.");
                    var legal = Simulation.Legal(game);
                    Assert(legal.Count > 0, $"Fuzz game {i} had 0 legal options at step {steps}");
                    PlayerTask chosen = game.Step == Step.BEGIN_MULLIGAN
                        ? legal.OfType<ChooseTask>().First()
                        : legal[rng.Next(legal.Count)];

                    if (!clonedThisGame && game.Step != Step.BEGIN_MULLIGAN && legal.Count > 1 && steps >= 8)
                    {
                        var cloned = game.CloneExact();
                        var cLegal = Simulation.Legal(cloned);
                        Assert(cLegal.Count == legal.Count, $"CloneExact legal count mismatch in game {i}");
                        if (cLegal.Count > 0)
                        {
                            var cTask = cLegal[rng.Next(cLegal.Count)];
                            Assert(Simulation.Process(cloned, cTask),
                                $"CloneExact failed to process {Simulation.TaskKey(cTask)} ({cTask.PlayerTaskType}) in game {i} ({d1.Label} vs {d2.Label})");
                        }
                        clonedThisGame = true;
                        clonesChecked++;
                    }

                    Assert(Simulation.Process(game, chosen),
                        $"Fuzz game {i} ({d1.Label} vs {d2.Label}) failed processing {Simulation.TaskKey(chosen)} ({chosen.PlayerTaskType}) at step {steps}, turn {game.Turn}, susp={game.Resolution.HasSuspendedEffect}");
                }
            }
            Assert(clonesChecked == fuzzGames, $"expected {fuzzGames} CloneExact checks, got {clonesChecked}");

            // 12. Unit test: ResolveBasicHeroPowerAlias rejects all 18 *_AT_132 upgraded skins + bp2/hp2/bp3, accepts valid basic skins.
            {
                string[] upgradedClassic =
                [
                    "CS1h_001_H1_AT_132", "CS1h_001_H2_AT_132",
                    "CS2_034_H1_AT_132", "CS2_034_H2_AT_132", "CS2_034_H3_AT_132",
                    "CS2_049_H1_AT_132", "CS2_049_H2_AT_132", "CS2_049_H3_AT_132", "CS2_049_H4_AT_132",
                    "CS2_101_H1_AT_132", "CS2_101_H2_AT_132", "CS2_101_H3_AT_132",
                    "CS2_102_H1_AT_132", "CS2_102_H2_AT_132", "CS2_102_H3_AT_132", "CS2_102_H4_AT_132",
                    "DS1h_292_H1_AT_132", "DS1h_292_H3_AT_132"
                ];
                foreach (string upg in upgradedClassic)
                    Assert(ResolveBasicHeroPowerAlias(upg) == null, $"ResolveBasicHeroPowerAlias downgraded upgraded classic HP {upg}");

                foreach (string upgModern in new[]
                {
                    "HERO_01bp2", "HERO_01bkhp2_gold", "HERO_05bmhp2_gold",
                    "HERO_08cshp2_bigglesworth", "HERO_08cshp2_necro", "HERO_11behp2_necro",
                    "HERO_06bp_H1_AT_132", "HERO_04fbp3", "HERO_08fbp3",
                    "HERO_09ce_metahp2", "HERO_09dbp2_Copy"
                })
                {
                    Assert(ResolveBasicHeroPowerAlias(upgModern) == null,
                        $"ResolveBasicHeroPowerAlias downgraded upgraded/non-basic modern HP {upgModern}");
                }

                var expectedAccepted = new (string Input, string Expected)[]
                {
                    ("CS2_102_H1", "CS2_102"),
                    ("CS2_017_HS1", "CS2_017"),
                    ("DS1h_292_H1", "DS1h_292"),
                    ("CS1h_001_H2", "CS1h_001"),
                    ("HERO_09behp", "CS1h_001"),
                    ("HERO_06bp_H1", "CS2_017"),
                    ("HERO_01bkhp_gold", "CS2_102"),
                    ("HERO_05bmhp_gold", "DS1h_292"),
                    ("HERO_08cshp_bigglesworth", "CS2_034"),
                    ("HERO_08cshp_necro", "CS2_034"),
                    ("HERO_11behp_necro", "HERO_11bp"),
                    ("HERO_02cd_metahp", "CS2_049"),
                    ("HERO_09dbp_Copy", "CS1h_001"),
                };
                foreach (var (input, expected) in expectedAccepted)
                {
                    string actual = ResolveBasicHeroPowerAlias(input);
                    Assert(actual == expected, $"ResolveBasicHeroPowerAlias({input}) expected {expected}, got {actual ?? "null"}");
                }
            }

            // 13. Unit test: 3 reprinted/original cards (CORE_CS3_008, CORE_REV_332, RLK_744) Implemented == true & functional.
            {
                var expectedReprints = new (string CardId, int DbfId)[]
                {
                    ("CORE_CS3_008", 62462),
                    ("CORE_REV_332", 118084),
                    ("RLK_744", 82072),
                };
                foreach (var (cardId, dbfId) in expectedReprints)
                {
                    var byId = Cards.FromId(cardId);
                    var byDbf = Cards.FromAssetId(dbfId);
                    Assert(byId is { Implemented: true } && !WildMetadataRegistry.IsMetadataOnly(byId) && byId.AssetId == dbfId,
                        $"Reprint card {cardId} missing or unimplemented (AssetId={byId?.AssetId})");
                    Assert(byDbf != null && byDbf.Id == cardId,
                        $"Cards.FromAssetId({dbfId}) expected {cardId}, got {byDbf?.Id ?? "null"}");
                }

                // Functional check: CORE_CS3_008 discounts weapon; CORE_REV_332 buffs hand minion on damage; RLK_744 discounts on corpses spent.
                var g1 = CreateSandboxGame(seed: 1301);
                g1.Player1.BaseMana = 10; g1.Player1.UsedMana = 0;
                var coreDeckhand = AddHand(g1.Player1, "CORE_CS3_008");
                var axe1 = AddHand(g1.Player1, "CS2_106");
                var axe2 = AddHand(g1.Player1, "CS2_106");
                PlayFromHand(g1, g1.Player1, coreDeckhand);
                Assert(axe1.Cost == 2 && axe2.Cost == 2, $"CORE_CS3_008 did not discount weapons: {axe1.Cost}, {axe2.Cost}");
                PlayFromHand(g1, g1.Player1, axe1);
                Assert(axe2.Cost == 3, $"CORE_CS3_008 second weapon did not revert to 3: {axe2.Cost}");

                var g2 = CreateSandboxGame(seed: 1302);
                g2.Player1.BaseMana = 10; g2.Player1.UsedMana = 0;
                var coreExt = AddHand(g2.Player1, "CORE_REV_332");
                PlayFromHand(g2, g2.Player1, coreExt);
                var handTarget = (Minion)AddHand(g2.Player1, "CS2_182");
                var yod = AddHand(g2.Player1, "YOD_022");
                PlayFromHand(g2, g2.Player1, yod);
                var extra = AddHand(g2.Player1, "CS2_188");
                PlayFromHand(g2, g2.Player1, extra);
                Assert(handTarget.AttackDamage > 4 && handTarget.Health > 5,
                    $"CORE_REV_332 did not buff hand minion on friendly damage: {handTarget.AttackDamage}/{handTarget.Health}");

                var g3 = CreateSandboxGame(seed: 1303, heroClass: CardClass.DEATHKNIGHT, enableCorpses: true);
                g3.Player1.BaseMana = 10; g3.Player1.UsedMana = 0;
                g3.Player1[GameTag.CORPSES] = 10;
                var giant = AddHand(g3.Player1, "RLK_744");
                SummonMinion(g3.Player1, "CS2_182");
                PlayFromHand(g3, g3.Player1, AddHand(g3.Player1, "RLK_707")); // spends 5 corpses
                Assert(giant.Cost == 4, $"RLK_744 expected cost 4 after 5 corpses spent, got {giant.Cost}");
            }

            // 14. Unit test: AdvisorEngine restores live cross-turn CS3_008e player enchantment without double discounting.
            {
                var liveReq = new AdvisorRequest
                {
                    Turn = 4,
                    WeWentFirst = true,
                    OwnHero = new LiveHeroDto
                    {
                        EntityId = 10, HeroPowerEntityId = 11, Class = "WARRIOR", CardId = "HERO_01",
                        BaseHealth = 30, BaseMana = 4, UsedMana = 0, MaxMana = 10, HeroPowerId = "CS2_102", HeroPowerCost = 2
                    },
                    EnemyHero = new LiveHeroDto
                    {
                        EntityId = 20, HeroPowerEntityId = 21, Class = "WARRIOR", CardId = "HERO_01",
                        BaseHealth = 30, BaseMana = 4, MaxMana = 10, HeroPowerId = "CS2_102", HeroPowerCost = 2
                    },
                    OwnHand =
                    [
                        new LiveHandCardDto { EntityId = 101, CardId = "CS2_106", CardType = "WEAPON", Cost = 2, Attack = 3, Health = 2 },
                        new LiveHandCardDto { EntityId = 102, CardId = "CS2_106", CardType = "WEAPON", Cost = 2, Attack = 3, Health = 2 }
                    ],
                    OwnActiveEnchantments =
                    [
                        new LiveActiveEnchantmentDto { EntityId = 910, CardId = "CS3_008e" }
                    ]
                };
                var liveWarnings = new List<string>();
                var liveSevere = new List<string>();
                var liveGame = BuildLiveSnapshot(liveReq, meta, liveWarnings, out _, wildMode: true, severeWarnings: liveSevere);
                Assert(liveSevere.Count == 0, $"live CS3_008e restore produced severe warnings: {string.Join("; ", liveSevere)}");
                Assert(liveGame.Player1.AppliedEnchantments?.Any(e => e.Card.Id == "CS3_008e") == true,
                    "live CS3_008e was not attached to Player1");
                var liveW1 = liveGame.Player1.HandZone[0];
                var liveW2 = liveGame.Player1.HandZone[1];
                Assert(liveW1.Cost == 2 && liveW2.Cost == 2,
                    $"live CS3_008e double-discounted or missed weapon cost: w1={liveW1.Cost}, w2={liveW2.Cost}");
                int mana0 = liveGame.Player1.RemainingMana;
                PlayFromHand(liveGame, liveGame.Player1, liveW1);
                Assert(mana0 - liveGame.Player1.RemainingMana == 2,
                    $"playing discounted live weapon spent {mana0 - liveGame.Player1.RemainingMana} mana instead of 2");
                Assert(liveGame.Player1.AppliedEnchantments?.Any(e => e.Card.Id == "CS3_008e") != true,
                    "live CS3_008e was not consumed after playing a weapon");
                Assert(liveW2.Cost == 3,
                    $"second weapon cost did not revert to 3 after consuming live CS3_008e: cost={liveW2.Cost}");
            }

            Console.WriteLine($"wild-cards-verify: 30/30 不是海盗战/狂野弃牌术/残骸DK Implemented (0 MetadataOnly), 6+7+1+3 card scripts verified, " +
                $"HeroPowerAlias/CS3_008e/ULD_163-null/RLK_534-SD/DMF_119-RNG verified, " +
                $"{mvpDecks.Length} MVP + {closeDecks.Length} close decks 100% Implemented, {fuzzGames} fuzz games ({clonesChecked} CloneExact checks) 0 errors; PASS");
            return 0;
        }
        finally
        {
            WildMetadataRegistry.ResetForTest();
        }

        static Game CreateSandboxGame(int seed, CardClass heroClass = CardClass.WARRIOR, bool enableCorpses = false)
        {
            var baseDeck = Enumerable.Repeat(Cards.FromId("CS2_182"), 30).ToList();
            var config = new GameConfig
            {
                Player1Name = "P1", Player2Name = "P2",
                Player1HeroClass = heroClass, Player2HeroClass = CardClass.WARRIOR,
                Player1HeroCard = Cards.HeroCard(heroClass), Player2HeroCard = Cards.HeroCard(CardClass.WARRIOR),
                Player1Deck = baseDeck, Player2Deck = baseDeck.ToList(),
                FormatType = FormatType.FT_WILD, PoolFormat = GenerationFormat.Standard,
                EnableCorpses = enableCorpses,
                StartPlayer = 1, Shuffle = false, RandomSeed = seed, SkipMulligan = true, History = false, Logging = false
            };
            var game = new Game(config);
            game.StartGame();
            ClearZone(game.Player1.HandZone);
            ClearZone(game.Player2.HandZone);
            ClearZone(game.Player1.DeckZone);
            ClearZone(game.Player2.DeckZone);
            game.CurrentPlayer = game.Player1;
            return game;

            static void ClearZone(SabberStoneCore.Model.Zones.Zone<IPlayable> zone)
            {
                foreach (var item in zone.ToArray())
                    zone.Remove(item);
            }
        }

        static IPlayable AddHand(Controller c, string cardId) =>
            Entity.FromCard(c, Cards.FromId(cardId), new EntityData { [GameTag.ZONE] = (int)Zone.HAND }, c.HandZone);

        static IPlayable AddDeck(Controller c, string cardId) =>
            Entity.FromCard(c, Cards.FromId(cardId), new EntityData { [GameTag.ZONE] = (int)Zone.DECK }, c.DeckZone);

        static Minion SummonMinion(Controller c, string cardId)
        {
            var m = (Minion)Entity.FromCard(c, Cards.FromId(cardId), new EntityData { [GameTag.ZONE] = (int)Zone.PLAY });
            Generic.SummonBlock.Invoke(c.Game, m, -1, c.Hero);
            c.Game.DeathProcessingAndAuraUpdate();
            return m;
        }

        static void PlayFromHand(Game game, Controller c, IPlayable card, ICharacter target = null)
        {
            var task = c.Options().FirstOrDefault(t =>
                t.PlayerTaskType == PlayerTaskType.PLAY_CARD && t.Source == card &&
                (target == null || t.ActionTarget == target));
            if (task == null)
                throw new InvalidOperationException($"No PLAY_CARD option for {card.Card.Id} (target={target?.Card.Id ?? "null"}).");
            if (!game.Process(task))
                throw new InvalidOperationException($"Failed to play {card.Card.Id}.");
        }

        static void AttackTarget(Game game, Controller c, ICharacter attacker, ICharacter target)
        {
            var task = c.Options().FirstOrDefault(t =>
                (t.PlayerTaskType == PlayerTaskType.MINION_ATTACK || t.PlayerTaskType == PlayerTaskType.HERO_ATTACK) &&
                t.Source == attacker && t.ActionTarget == target);
            if (task == null)
                throw new InvalidOperationException($"No ATTACK option for {attacker.Card.Id} -> {target.Card.Id}.");
            if (!game.Process(task))
                throw new InvalidOperationException($"Failed attack {attacker.Card.Id} -> {target.Card.Id}.");
        }
    }
}
