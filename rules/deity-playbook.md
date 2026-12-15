# Deity playbook

Hard triggers and benchmarks for Deity (Gathering Storm). The AI starts with extra
units and settlers and gets hidden combat and yield bonuses; a passive player falls
behind by T50 and never catches up. Fast expansion plus targeted aggression is the
standard counter.

Rule numbers were checked against the installed game data (Gathering Storm plus all
DLC through the Leader Pass). Items marked "engine behavior" are community-tested
and not in the data files. Mods (like this game's Rome kit) can change unit stats.

Check numbers against the game files, not web guides (they were wrong on many
points in Dec 2026, and Fandom blocks fetches). The game is installed at
`~/.local/share/Steam/steamapps/common/Sid Meier's Civilization VI/`:

- Rules data: `Base/Assets/Gameplay/Data/` and `DLC/Expansion2/Data/`. Gathering
  Storm loads the `Expansion1_*.xml` copies inside `Expansion2`, not
  `DLC/Expansion1`. Later files `<Update>` or `<Delete>` earlier rows.
- Other DLC can override too: `DLC/Ethiopia/Data/` replaces every city-state
  envoy bonus.
- The game's own UI Lua in the same install is the best source for real API
  names before writing a Lua call.
- Engine formulas (district cost, chop scaling, World Congress vote costs) are
  not in the XML.

## Benchmarks (check every 10 turns)

| Turn | Cities (settled or captured) |
|------|------------------------------|
| T50  | 3-4 |
| T70  | 5-6 |
| T100 | 8+  |

- Conquest counts. A captured city is a free, already-grown city with districts, so
  taking a neighbor's cities replaces Settlers, not just adds to them.
- **Trigger:** below the benchmark -> either the best food/production city queues a
  Settler this turn (if it finishes in 12 turns or less), or the plan names the city
  you will capture instead and the turn you'll take it.
- Keep growing until ~8 cities. Pack cities ~4-5 tiles apart; sharing tiles is fine.
- A Settler needs the city at pop 2+. Run Colonization (+50% Settlers) while building them.

## Neighbors who block growth

- A neighbor whose borders or cities box you in caps your city count for the whole
  game. On Deity, taking them out early is usually right, and easier than it will
  ever be again (no walls, few units, tier-1 government).
- **Trigger:** if no good settle spots remain within reach and a neighbor's cities
  sit in the space you'd expand into, make that neighbor the war target in the plan,
  with a push turn and the army it needs.
- Settler stealing: the AI moves Settlers and Builders lightly escorted. Capturing
  one is a free city or 3 builder charges, and is often worth declaring war for in
  the first ~40 turns (a captured Settler stays a Settler). Scouts can capture
  civilians too, so a scout shadowing an AI Settler is enough. Declare the turn
  before a capture is reachable (combat syncs next turn).

## Opening (T1-30)

- Settle on T1-2; move at most 1 tile unless that reaches fresh water or coast.
- Typical order: Scout or Slinger, Slinger/Warrior, Settler (at pop 2), Settler, Builder.
- Expect an AI rush wave by T12-35 in most games (5-6 warriors plus slingers/archers).
  Have 3+ military units by T20 and fortify them on hills/forest near the capital.
  Let barbarians and the AI attack into you; don't charge out with warriors.
- Clear barbarian camps within ~6 tiles fast (XP, gold, +era score, fewer raids).

## Policies and government

- Policy and government changes are free on the turn a civic completes (otherwise
  they cost gold). **Trigger:** on every civic completion, re-slot cards to match
  what the cities are building right now:
  - Settlers -> Colonization. Builders -> Ilkum (+30%). Ancient/Classical military -> Agoge (+50%).
  - Barbarians around -> Discipline (+5 CS vs barbarians). Otherwise Urban Planning
    (+1 production every city); God King (+1 faith, +1 gold in the capital) is weaker
    after the first few turns.
- Feudalism builder wave: queue Builders everywhere under Ilkum and finish them just
  before Feudalism (unlocking Serfdom makes Ilkum obsolete), then build more under
  Serfdom (+2 charges each).
- Governments (slots military/economic/diplomatic/wildcard):
  - Classical: Classical Republic 0/2/1/1 (+1 housing, +1 amenity in cities with a
    district) for peaceful growth; Oligarchy 2/1/0/1 (+4 CS land melee) for early war.
  - Medieval/Renaissance: Merchant Republic 1/2/2/1, Monarchy 2/1/1/2 (+housing per
    wall level), Theocracy 2/2/1/1 if spending faith.
  - Modern: Democracy 1/3/2/2 for peaceful play, Fascism 4/1/1/2 (+5 CS all units)
    for domination.
  - Each tier adds +1 favor/turn (0/1/2/3/4) and more envoys, so move up tiers early.

## Builders and chopping

- Base chop: forest 20 production, rainforest 10 production + 10 food, marsh 20
  food. The engine scales it up as the game advances (community-tested, not in the
  XML), and Magnus (Groundbreaker) adds +50%. Early chops go into Settlers
  (Colonization) or military (Agoge) to stack the policy bonus.
- Charge order: farms/mines on worked tiles, then luxury/strategic resources, then chops.

## Districts

- District cost scales with game progress and is **locked when placed** (engine
  behavior, community-tested; not in the XML).
  **Trigger:** when a district unlocks and the city has a free slot, place it now
  (even 1 turn of production locks the price), then finish it later.
- A district type costs 25% less while you own fewer of it than the average civ,
  so spread types early.
- Order per city: Campus first in most cities, then Commercial Hub (on a river) or
  Harbor (coastal), Industrial Zone in production cities, Theater Square for culture.
  Government Plaza early in one city (State Workforce, max 1): +1 adjacency to an
  adjacent Campus, Holy Site, Theater, Commercial Hub, Harbor or Industrial Zone.
  Holy Site only for a religion/faith plan or a +3 adjacency tile.
- Those same specialty districts get +1 per 2 adjacent districts: cluster them.

## Governors

- Expanding: Magnus first in the capital (Provision: Settlers don't cost population).
- Science/culture: Pingala early (+15% science and culture; then Researcher +1
  science per citizen or Connoisseur +1 culture per citizen).
- Magnus Surplus Logistics: +20% growth, and routes ending in his city give the
  origin city +2 food.
- Frontline city at war: Victor. Builder charges: Liang. City-state suzerainty: Amani.
- A newly settled or captured city with low loyalty gets a governor the same turn.

## City-states and envoys

Envoy bonuses (Ethiopia pack values; most web guides show the old ones). Tiers stack,
need only peace with the city-state, and don't need suzerainty:

| Type | 1 envoy | 3 envoys | 6 envoys |
|---|---|---|---|
| Scientific | +1 science: capital + each Library | +2 each University | +3 each Research Lab |
| Cultural | +1 culture: capital + each Amphitheater | +2 each Art/Archaeology Museum | +3 each Broadcast Center |
| Religious | +1 faith: capital + each Shrine | +2 each Temple | +3 each worship building |
| Trade | +2 gold: capital + each Market/Lighthouse | +4 each Bank/Shipyard | +6 each Stock Exchange/Seaport |
| Industrial | +1 production: capital + each Workshop | +2 each Factory | +3 each Power Plant |
| Militaristic | +1 unit production: capital + each Barracks/Stable | +2 each Armory | +3 each Military Academy |

Consulate (3-tier) and Chancery (6-tier) in the Diplomatic Quarter also count as
those buildings for every type.

- Suzerain = at least 3 envoys AND strictly more than every other civ (a tie means
  no suzerain). It gives +1 favor/turn, the city-state's resources, its unique
  bonus, levy rights, and its units join your wars.
- **Allocation rules:**
  - New city-state met -> 1 envoy there this turn (the free first-meet envoy is
    separate). The 1-envoy bonus scales with your buildings, so this is usually the
    best envoy you can spend.
  - Nobody else has envoys there -> stop at 3. Don't stack past 3 to "defend" an
    uncontested city-state; spend on the next one instead.
  - Rival has envoys there -> only commit if you can finish strictly ahead with a
    1-2 envoy buffer. Skip races where the Deity AI already has 5+.
  - Go to 6 only when you own several of that type's tier-3 buildings, or a Chancery.
  - Tier-3 priority: Trade, then your victory type (Scientific/Cultural), then
    Industrial. Religious only with Temples; Militaristic for levies or a unique bonus.
  - Spend envoys the turn you get them, unless banking for a suzerain swing.
- Diplomatic League (Political Philosophy) makes your first envoy in each city-state
  count double: slot it while meeting many new city-states.
- Diplomatic Quarter (Mathematics, max 1): build it next to the city center for +1
  envoy; Consulate +2 envoy points/turn.
- Envoy income roughly doubles per government tier, another reason to switch to
  Tier 2 early.
- Declaring war on a city-state wipes your envoys there and costs 50 grievances
  (100 if you were suzerain). Conquering one costs 50 with every civ.
- Quests (trade route, district, Eureka, camp within 5 tiles, etc.) give envoys.
  Do the ones you'd do anyway; don't divert production for them.

## Era score

- Base thresholds: Dark Age below 14, Golden Age at 28. Each city raises them by 1,
  each past Golden Age by 5, each past Dark Age lowers them by 5.
- Moments: clear a camp +2 (+3 within 6 tiles of your city, Ancient-Medieval only),
  meet a civ +1, natural wonder +1 (+3 world first), first suzerain of a city-state
  +2, a high-adjacency district +3, a unique district +4, a wonder +4.
- **Trigger:** 10 turns before the era ends, if era score is below the Normal
  threshold in `get_game_overview`, spend those turns on the cheapest moments above.
- Dedications (Classical-Renaissance for Monumentality):
  - Monumentality: +1 era score per new specialty district; in a Golden Age, faith
    buys Settlers/Builders and they're 30% cheaper. Default for expansion.
  - Free Inquiry: +1 per Eureka and science building. Reform the Coinage: +1 per
    completed trade route. Exodus: +2 per first conversion of a city.

## War against the Deity AI

- The AI focuses the weakest or most damaged unit in reach and keeps attacking
  through heavy losses. Never end a turn with a wounded unit it can reach.
- Defense: hills +3 and woods/rainforest +3 (separate terrain and feature bonuses).
  Defending across a river is +5. Marsh and floodplains are -2 for the defender.
  Fortify is +3 after one turn and +6 after two.
- Healing per turn: city 20, own territory 15, neutral 10, enemy 5. Hold chokepoints
  inside your borders.
- Damage is 24 + random 0-12 (avg 30) at even strength, scaled by e^(0.04 * CS diff):
  +10 CS is ~1.5x damage, +17 ~2x, -10 ~0.67x. The Deity AI has a hidden combat
  bonus, so want a margin before melee attacks, and only attack at a CS deficit to
  finish a kill.
- Flanking (+2 per extra adjacent friendly melee unit, melee attacks only) and
  support (+2 per adjacent friendly when defending vs melee) only exist for a player
  who has the Military Tradition civic.
- Melee from a tile on the same river bank as the target: across a river the
  defender gets +5 (T69 Rome, 41 damage instead of ~55). Find the right tiles with
  `Map.GetPlot(tx,ty):IsRiverCrossingToPlot(Map.GetAdjacentPlot(tx,ty,d))`, d=0..5.
- Ranged units under ~50 HP end the turn out of enemy reach, never on open ground
  next to an enemy (T56 Rome, a 36 HP archer died to a skirmisher). If it can't
  retreat after shooting, don't shoot.
- Melee facing crossbows/archers: take Tortoise (+10 vs ranged) as the next
  promotion before the push (T67 Rome, Tarsus).
- Iron is scarce early: upgrading a Warrior to a Swordsman (or the civ's unique,
  e.g. Legion) costs ~5-6 iron + gold vs 10 iron for a new unit.
- Naval melee (Galley, Caravel):
  - Can capture coastal cities, so bring one against a coastal target for a second
    attack direction (T67 Rome). Check the water route with
    `UnitManager.GetMoveToPath`: galleys can't enter ocean, and the city itself
    blocks coastal paths (T82, a galley route wrapped 6 tiles around).
  - Can't attack land units, even on coastal tiles (T105). Only naval ranged
    (Quadrireme, Frigate) hits land.
  - Usually the fastest unit of its era: good for exploring and meeting civs.
    Upgrading an old galley is far cheaper than buying a new ship (240g vs 640g).
- Pillage (costs 3 moves): only farms, fishing boats and similar food tiles heal
  (+50 HP). Mines/lumber mills give 50 gold; quarries, pastures, plantations and
  camps give 25 faith. Districts: Campus/IZ science, Holy Site faith, Theater
  culture, Commercial Hub/Harbor gold.
- Sieging a walled city:
  - Damage to walls: melee/cavalry 15%, land ranged 50% (and -17 RS), siege units 100%.
    Wall HP: Ancient 100, Medieval 200, Renaissance 300.
  - Battering Ram only beats Ancient walls. Siege Tower (Machinery in GS) works on
    Ancient and Medieval, not Renaissance.
  - Order each turn: siege, then ranged, then melee. Hit the walls every turn; they
    start repairing after 3 turns without an attack.
  - Occupy or zone all 6 tiles around the city so the garrison can't heal. Ranged
    and siege units have no zone of control and only cover their own tile; check
    with `siege_ring_gaps` (`civ_mcp.scripting.helpers`) before ending a siege
    turn (T82 Rome, one unzoned hill let Tarsus heal 184 -> 200).
  - Any unit under ~60 HP ends 3+ tiles from every walled enemy city, not just the
    target (T82 and T85 Rome, a 48 HP Onager was shot dead 2 tiles out).
  - Pillaging needs moves left over, so a 2-move unit can't step onto a farm and
    pillage the same turn.
  - Only melee units capture. Bring a melee unit with moves left to the final hit.
- War cost: a formal war (denounce, then wait 5 turns) costs 2/3 the grievances of a
  surprise war; razing costs 3x keeping. Keep captured cities and garrison them
  (+5 loyalty on Emperor+). Captured cities arrive with 50 loyalty.
- War weariness: +2 per fight in foreign land, +3 per unit killed; 400 points = -1
  amenity. It decays 50/turn at war and 200/turn at peace, so fight at home if you can.
- The AI rarely cedes cities in peace deals: take what you want first, then propose peace.

## Economy

- Trade route slots: Foreign Trade civic +1, then +1 per city with a Market or
  Lighthouse (max +1 per city; the district alone gives nothing). Building the
  first Market/Lighthouse is how you add routes.
- Fill every trade route slot. Domestic route yields go to the ORIGIN city, so to
  feed a new/small city, start the route there (rebase the trader with `teleport`)
  and send it to a developed city, until it reaches ~pop 8; then international for gold
  (user correction, game 2). Compare yields in `get_trade_destinations`.
  - Domestic: +1 food +1 production from the city center, +1 food per Campus/Holy
    Site/Theater, +1 production per Commercial Hub/Harbor/IZ/Encampment.
  - International: +3 gold from the city center and each Commercial Hub/Harbor,
    +1 science/faith/culture per Campus/Holy Site/Theater.
  - Routes also carry religious pressure both ways (destination full, origin half).
- Sell surplus luxuries to Friendly AIs for gold per turn; test with `propose_trade`
  mode="test" first. The AI pays more for strategics it has none of.
- Strategic resources are a stockpile with a cap: units and upgrades spend them.
- Diplomatic favor sells for gold. Early on, before a diplomatic victory push or a
  vote you care about, sell spare favor to AIs for gold or GPT (`propose_trade`,
  test first). Keep a reserve only once World Congress votes matter to you.

## Secret Societies (game mode)

Data: `DLC/Ethiopia/Data/Ethiopia_SecretSocieties_MODE.xml`. Each society is a
governor; joining = `appoint_governor("GOVERNOR_<SOCIETY>")`. Join only one, ever,
and it can't be undone. The first discovery gives +1 governor title. Society
promotions unlock by era (Medieval, Industrial, Atomic) and can't be assigned to a city.

| Society | Discovered by | Tier 1 | Medieval | Industrial |
|---|---|---|---|---|
| Hermetic Order | natural wonder (100%) | Ley Lines: +2 adjacency per adjacent Ley Line for every specialty district | Alchemical Society (University, +gold = Campus science adjacency) | Ley Lines +1 yield per Great Person earned |
| Owls of Minerva | meeting a city-state (80%) | +1 Economic slot; trade routes to a city-state give 1 envoy there (tier 1 needs an envoy sent) | Gilded Vault (Bank, +culture = Commercial Hub gold adjacency; +1 trade route with a Harbor) | +1 Wildcard slot, +2 spies |
| Voidsingers | goody hut (70%) | Old God Obelisk (Monument, any-Great-Work slot, +1 loyalty) | Cities get 20% of faith as gold, science and culture | Cultists (faith-bought, -10 loyalty in foreign cities) |
| Sanguine Pact | barb camp clear (70%) | Vampire in the capital | Vampire + Vampire Castles | Vampires -5 CS to adjacent enemies |

- Pick the society that fits the plan: Hermetic for science or culture (Ley Line
  Campuses/Theaters), Owls for diplomacy or trade, Voidsingers for religion,
  Sanguine for early domination. When it's a close call, lean Owls: gold helps every
  victory type (user tip, game 2). Don't just take whichever popup comes first.
- **Trigger:** on `SOCIETY_DISCOVERED`, decide that turn: join if it's the target
  society, or note in the plan which trigger we're chasing for the right one
  (send a scout to a natural wonder, meet a city-state, pop a hut, clear a camp).
- Hermetic: join before placing districts. Ley Lines (flat or hill desert, plains,
  grass, tundra) get revealed on join; site Campus/IZ/Theater/Hub next to them.
- Diplomacy: AIs in the same society get +8 opinion of us (plus alliance points),
  AIs in a different one get -5. Joining picks a side; weigh which neighbors are in which.

## Victory notes

- Science (GS): Earth Satellite, Moon Landing, Mars Colony, Exoplanet Expedition, then
  the ship travels before the win. Spaceport needs flat land.
- Culture: win when your visiting tourists exceed every civ's domestic tourists.
  Open borders and a trade route each add +25% tourism toward that civ.
- Religion: if a rival religion nears majority everywhere, war its leader and take
  its holy city; Inquisitors in key cities stop most AI conversion.
- Diplomatic: 20 DVP. The AI votes against the leader; save favor for decisive votes.
  - Voting for the winning option and target gives +1 DVP.
  - DVP resolution: Option A gives the target +2, Option B -2.
  - Border Control Treaty: 2 votes on A for yourself (districts become culture bombs).
    The AI splits targets, so 2 votes usually wins (user tip, T147 India).
  - **Trigger:** if the AI bloc will strip you (B on you) and you can't outvote it,
    vote B on yourself too. You lose 2 and gain 1 for being on the winning side, so
    -1 instead of -2.
