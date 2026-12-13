"""팀원 3: 데이터·계산·검증. 실제 출처 발췌 + 샘플 영양값으로 계산 경로를 검사합니다.

LangGraph·Gradio 없이 계산 함수만 직접 호출하므로 화면/AI 변경과 독립적으로 실행됩니다.
"""
import copy
import math
import random

import pytest

from fridge_protein.food_picker import PROFILES, stock_from_selection
from fridge_protein.meal_planner import recipe_plan, validate_plan
from fridge_protein.nutrition import SAMPLE_FOODS, Food
from fridge_protein.planner import inventory_from_rows, protein_target
from fridge_protein.verified_recipes import (add_pantry, combine_candidates,
                                             load_verified_documents, prepare_verified)

UNITS = {"계란": 50, "체다치즈": 20}
DEFAULT = [["계란", 4, "개"], ["소고기", 200, "g"], ["체다치즈", 2, "장"], ["두부", 300, "g"]]
AMPLE = [["계란", 8, "개"], ["소고기", 400, "g"], ["체다치즈", 4, "장"], ["두부", 600, "g"]]


def build(quantities, meals=3, pantry=True, weight=60, activity="근육 증가 목표", catalog=None):
    """simple_ui.generate와 같은 순서로 계산만 실행합니다."""
    catalog = dict(catalog or {f.id: f for f in SAMPLE_FOODS})
    labels = {row[0]: PROFILES[row[0]]["sample"] for row in quantities}
    rows = stock_from_selection(quantities, labels, catalog, UNITS)
    rows, catalog = add_pantry(rows, catalog, pantry, 20, 4)
    docs, _ = load_verified_documents()
    candidates, _ = prepare_verified(docs, rows, catalog, labels, UNITS)
    plan = recipe_plan(inventory_from_rows(rows, catalog), protein_target(weight, activity, meals), candidates)
    return validate_plan(plan, catalog), catalog


def used(plan, food_id):
    return sum(i["grams"] for m in plan["meals"] for i in m["items"] if i["food_id"] == food_id)


# ---------- 1. 실제 경로는 강화된 검증을 통과해야 합니다 ----------

@pytest.mark.parametrize("meals", [2, 3])
@pytest.mark.parametrize("quantities", [DEFAULT, AMPLE])
def test_real_recipes_pass_strict_validation(meals, quantities):
    plan, _ = build(quantities, meals)
    assert plan["kind"] == "recipe_meals" and len(plan["meals"]) == meals
    assert plan["deficit_g"] == pytest.approx(max(0, 96 - plan["protein_g"]), abs=1e-6)


def test_random_stock_never_overused_and_numbers_consistent():
    rng = random.Random(2026)
    labels = list(PROFILES)
    for _ in range(200):
        chosen = rng.sample(labels, rng.randint(1, len(labels)))
        quantities = [[label, round(rng.uniform(0.5, 10), 1) if PROFILES[label]["unit"] != "g"
                       else round(rng.uniform(10, 800)), PROFILES[label]["unit"]] for label in chosen]
        pantry = rng.random() < 0.8
        plan, catalog = build(quantities, rng.choice([2, 3]), pantry, rng.uniform(40, 110),
                              rng.choice(["활동적인 성인", "근육 증가 목표", "근력 훈련"]))
        allowed = {PROFILES[label]["sample"] for label in chosen} | ({"P_OIL", "P_SALT"} if pantry else set())
        for left in plan["leftovers"]:
            assert used(plan, left["food_id"]) <= left["available_g"] + 1e-7
            assert left["left_g"] >= 0
        for meal in plan["meals"]:
            assert {i["food_id"] for i in meal["items"]} <= allowed
            assert all(math.isfinite(i["grams"]) and i["grams"] > 0 for i in meal["items"])
        if not pantry:
            # 모든 실제 레시피가 소금·기름을 쓰므로, 보유 체크가 없으면 레시피 식단을 만들면 안 됩니다.
            assert plan["kind"] == "allocation_only"


# ---------- 2. 재료 부족 상황 ----------

def test_single_egg_shows_real_deficit_and_uses_at_most_one_egg():
    plan, _ = build([["계란", 1, "개"]], meals=3)
    assert used(plan, "S02") <= 50 + 1e-7
    assert plan["deficit_g"] > 80
    assert plan["deficit_g"] == pytest.approx(plan["target"]["daily_g"] - plan["protein_g"])


def test_cheese_only_cannot_make_recipe_meals():
    # 치즈만으로 만들 수 있는 실제 레시피가 없으므로 완성 식단처럼 보이면 안 됩니다.
    plan, _ = build([["체다치즈", 2, "장"]], meals=2)
    assert plan["kind"] == "allocation_only"


def test_unknown_energy_stays_unknown_through_strict_validation():
    catalog = {f.id: f for f in SAMPLE_FOODS}
    catalog["S03"] = Food("S03", "두부 (열량 미상)", 8, None, "live")
    plan, _ = build(DEFAULT, 2, catalog=catalog)
    assert plan["kcal"] is None


# ---------- 3. 잘못된 수치는 화면에 나가기 전에 막혀야 합니다 ----------

def _first_item(p):
    return next(m for m in p["meals"] if m["items"])["items"][0]


def _first_meal(p):
    return next(m for m in p["meals"] if m["items"])


def _shift_item_protein(p):
    # 끼니·하루 합계까지 같이 맞춰서, 영양DB 재계산만 잡아낼 수 있는 오류를 만듭니다.
    meal = _first_meal(p)
    meal["items"][0]["protein_g"] += 1
    meal["protein_g"] += 1
    p["protein_g"] += 1
    p["deficit_g"] = max(0, p["target"]["daily_g"] - p["protein_g"])
    meal["deficit_g"] = max(0, p["target"]["meal_g"] - meal["protein_g"])
    for c in meal.get("components", []):
        for i in c["items"]:
            if i["food_id"] == meal["items"][0]["food_id"]:
                i["protein_g"] += 1
                break
        break


TAMPER = {
    "재료 단백질": _shift_item_protein,
    "재료 열량": lambda p: _first_item(p).__setitem__("kcal", _first_item(p)["kcal"] + 10),
    "끼니 단백질": lambda p: _first_meal(p).__setitem__("protein_g", _first_meal(p)["protein_g"] + 1),
    "끼니 열량": lambda p: _first_meal(p).__setitem__("kcal", _first_meal(p)["kcal"] + 1),
    "하루 열량": lambda p: p.__setitem__("kcal", p["kcal"] + 1),
    "하루 부족량": lambda p: p.__setitem__("deficit_g", 0),
    "끼니 부족량": lambda p: _first_meal(p).__setitem__("deficit_g", _first_meal(p)["deficit_g"] + 5),
    "사용량 표시": lambda p: p["leftovers"][0].__setitem__("used_g", p["leftovers"][0]["used_g"] + 5),
    "남은 재고": lambda p: p["leftovers"][0].__setitem__("left_g", -1),
    "사용 중량": lambda p: _first_item(p).__setitem__("grams", float("nan")),
    "재고에 없는": lambda p: _first_meal(p)["items"].append({**_first_item(p), "food_id": "S01"}),
    "요리별 분량": lambda p: next(m for m in p["meals"] if m.get("components"))["components"][0]["items"][0]
                         .__setitem__("grams", 999),
    "끼니 수": lambda p: p["meals"].pop(),
}


@pytest.mark.parametrize("message", list(TAMPER))
def test_validate_rejects_wrong_numbers(message):
    plan, catalog = build(DEFAULT, 3)
    broken = copy.deepcopy(plan)
    TAMPER[message](broken)
    with pytest.raises(ValueError, match=message):
        validate_plan(broken, catalog)


def test_validate_without_catalog_still_checks_totals():
    # 기존 호출 방식(validate_plan(plan))도 계속 동작해야 합니다.
    plan, _ = build(DEFAULT, 2)
    validate_plan(copy.deepcopy(plan))
    broken = copy.deepcopy(plan)
    broken["protein_g"] += 1
    with pytest.raises(ValueError):
        validate_plan(broken)


# ---------- 4. 레시피가 늘어나도 조합이 잘리지 않아야 합니다 ----------

def test_combine_candidates_keeps_every_pair_when_recipes_grow():
    base = [{"id": f"R{i}", "title": f"R{i}", "url": "", "amounts": {"S03": 100.0},
             "protein_g": 8.0, "metadata": {}} for i in range(5)]
    result = combine_candidates(base)
    pairs = {c["id"].split(":")[0] for c in result if c.get("components")}
    assert pairs == {f"R{a}+R{b}" for a in range(5) for b in range(a + 1, 5)}
    assert len(result) == 5 + 10 * 19
