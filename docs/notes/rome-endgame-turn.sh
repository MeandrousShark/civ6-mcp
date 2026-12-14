#!/usr/bin/env bash
# Turn helpers for the civ daemon. Usage: turn.sh start | turn.sh finish
set -u
cd "$(dirname "$0")/../.." || exit 1
c=.venv/bin/civ

case "${1:-}" in
start)
    "$c" snapshot 2>&1 | rg "^== Turn|^!!|^Gold|^Research|IDLE|finished|LOST|VANISHED|pillaged" | rg -v "CITY_DAMAGED: (Edfu|Shedet|Sparda): walls"
    "$c" call get_pending_diplomacy 2>&1 | head -1
    "$c" call get_pending_trades 2>&1 | head -1
    "$c" orders 2>&1 | rg "SET|IDLE|DROP|ARRIVED|SKIP" | head -12
    # March loaded builders to a free tile near their nearest spaceport (builders can't stack)
    "$c" lua --write '
local SP = {{54,21},{67,30},{60,9}}
local taken = {}
local function civAt(x, y)
  for _, u in ipairs(Units.GetUnitsInPlot(Map.GetPlot(x, y))) do
    if GameInfo.Units[u:GetType()].FormationClass == "FORMATION_CLASS_CIVILIAN" then return true end
  end
  return false
end
local moved = 0
for _, u in Players[0]:GetUnits():Members() do
  if GameInfo.Units[u:GetType()].UnitType == "UNIT_BUILDER" and u:GetBuildCharges() >= 3 and u:GetMovesRemaining() > 0 then
    local best, bd
    for _, s in ipairs(SP) do
      local d = Map.GetPlotDistance(u:GetX(), u:GetY(), s[1], s[2])
      if not bd or d < bd then best, bd = s, d end
    end
    if bd > 2 then
      local target
      for r = 1, 2 do
        for _, p in ipairs(Map.GetNeighborPlots(best[1], best[2], r)) do
          local k = p:GetIndex()
          if not target and not taken[k] and not p:IsWater() and not p:IsImpassable() and p:GetOwner() == 0 and not civAt(p:GetX(), p:GetY()) then
            target = p
          end
        end
      end
      if target then
        taken[target:GetIndex()] = true
        local prm = {}
        prm[UnitOperationTypes.PARAM_X] = target:GetX()
        prm[UnitOperationTypes.PARAM_Y] = target:GetY()
        UnitManager.RequestOperation(u, UnitOperationTypes.MOVE_TO, prm)
        moved = moved + 1
      end
    end
  end
end
print("builders marching:", moved)'
    "$c" lua --ingame 'local vis=PlayersVisibility[0] for _,u in Players[5]:GetUnits():Members() do local t=GameInfo.Units[u:GetType()].UnitType if t:find("APOSTLE") and vis:IsVisible(u:GetX(),u:GetY()) and u:GetDamage()>40 then print("WOUNDED ES APOSTLE",u:GetX(),u:GetY(),"dmg",u:GetDamage()) end end'
    ;;
dump)
    # For each spaceport: bring the nearest loaded builder onto the tile, then spend its charges
    for sp in 54:21 67:30 60:9; do
        IFS=: read -r sx sy <<<"$sp"
        "$c" lua --write "
local sx, sy = $sx, $sy
local on
for _, u in ipairs(Units.GetUnitsInPlot(Map.GetPlot(sx, sy))) do
  if GameInfo.Units[u:GetType()].UnitType == 'UNIT_BUILDER' then on = u end
end
if not on then
  local best, bd
  for _, u in Players[0]:GetUnits():Members() do
    if GameInfo.Units[u:GetType()].UnitType == 'UNIT_BUILDER' and u:GetBuildCharges() >= 3 and u:GetMovesRemaining() > 0 then
      local d = Map.GetPlotDistance(u:GetX(), u:GetY(), sx, sy)
      if d <= 2 and (not bd or d < bd) then best, bd = u, d end
    end
  end
  if best then
    local p = {}
    p[UnitOperationTypes.PARAM_X] = sx
    p[UnitOperationTypes.PARAM_Y] = sy
    UnitManager.RequestOperation(best, UnitOperationTypes.MOVE_TO, p)
  end
end" >/dev/null
        sleep 2
        "$c" lua --write "
for _, u in ipairs(Units.GetUnitsInPlot(Map.GetPlot($sx, $sy))) do
  if GameInfo.Units[u:GetType()].UnitType == 'UNIT_BUILDER' then
    local ok = UnitManager.CanStartCommand(u, UnitCommandTypes.PROJECT_PRODUCTION, nil, true)
    print('spaceport ($sx,$sy) builder', u:GetID(), 'charges', u:GetBuildCharges(), 'dump', tostring(ok))
    if ok then UnitManager.RequestCommand(u, UnitCommandTypes.PROJECT_PRODUCTION) end
  end
end"
    done
    ;;
finish)
    # Last step of the turn: FinishMoves every unit with moves left, except the ones the user drives
    user_units="10354739"  # Giant Death Robot: user-controlled
    left=$("$c" lua --ingame 'for _,u in Players[0]:GetUnits():Members() do if u:GetMovesRemaining()>0 and u:GetX()>=0 then print(u:GetID()) end end')
    n=0
    for u in $left; do
        case " $user_units " in *" $u "*) continue ;; esac
        "$c" call unit_action unit_id="$u" action=skip >/dev/null 2>&1
        n=$((n + 1))
    done
    echo "skipped $n (user units left alone)"
    "$c" snapshot 2>&1 | rg "IDLE|NO_RESEARCH|NO_CIVIC"
    "$c" call get_pending_diplomacy 2>&1 | head -1
    ;;
*)
    echo "usage: turn.sh start|finish" >&2
    exit 2
    ;;
esac
