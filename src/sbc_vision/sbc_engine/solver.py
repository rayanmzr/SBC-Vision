"""Contraintes dynamiques, optimisation globale et vérification en Python."""

import time
from collections import Counter, defaultdict
from fractions import Fraction

from ortools.sat.python import cp_model

from .models import Assignment, Candidate, Challenge, SolverResult

THRESHOLDS = {"club_id": (2, 4, 7), "nation_id": (2, 5, 8), "league_id": (3, 5, 8)}


def compare(actual, op, expected):
    return {"min": actual >= expected, "max": actual <= expected, "exact": actual == expected}[op]


def matches_position(challenge, card, position):
    return challenge.position_mode == "any" or position in card.positions


def quality_matches(challenge, card):
    if challenge.card_level is None:
        return True
    levels = {"BRONZE": 0, "SILVER": 1, "GOLD": 2}
    return card.card_level in levels and compare(
        levels[card.card_level], challenge.card_level_op, levels[challenge.card_level]
    )


def team_rating(ratings):
    # Référence à onze joueurs : correction des notes au-dessus de la moyenne, puis arrondi.
    average = Fraction(sum(ratings), 11)
    corrected = sum(ratings) + sum(max(Fraction(r) - average, 0) for r in ratings)
    return int(corrected + Fraction(1, 2)) // 11


def chemistry(cards):
    counts = {field: Counter(getattr(c, field) for c in cards) for field in THRESHOLDS}
    return sum(
        min(
            3,
            sum(
                counts[field][getattr(c, field)] >= threshold
                for field, thresholds in THRESHOLDS.items()
                for threshold in thresholds
            ),
        )
        for c in cards
    )


def metric(rule, cards, challenge):
    field = {"nation": "nation_id", "league": "league_id", "club": "club_id"}
    name = rule.metric
    if name == "players":
        return len(cards)
    if name == "item_score":
        return challenge.score_progress + sum(c.item_score for c in cards)
    if name == "rare":
        return sum(c.is_rare for c in cards)
    if name == "rarity":
        return sum(c.rare_type == rule.target for c in cards)
    if name == "quality":
        return sum(c.card_level == rule.target for c in cards)
    if name == "rated":
        return sum(c.rating >= rule.target for c in cards)
    if name in field:
        targets = rule.target if isinstance(rule.target, list) else [rule.target]
        return sum(getattr(c, field[name]) in targets for c in cards)
    if name in {"nations", "leagues", "clubs"}:
        return len({getattr(c, field[name[:-1]]) for c in cards})
    if name.startswith("same_"):
        return max(Counter(getattr(c, field[name[5:]]) for c in cards).values(), default=0)
    return team_rating([c.rating for c in cards]) if name == "team_rating" else chemistry(cards)


def condition_checks(challenge, cards):
    """Recalculer les valeurs de chaque règle depuis les cartes retenues, sans OR-Tools."""
    checks = []
    for rule in challenge.conditions:
        missing = (
            (rule.metric == "item_score" and any(c.item_score is None for c in cards))
            or (
                rule.metric in {"club", "clubs", "same_club", "chemistry"}
                and any(c.club_id is None for c in cards)
            )
            or (rule.metric == "rarity" and any(c.rare_type is None for c in cards))
            or (rule.metric == "quality" and any(c.card_level is None for c in cards))
            or (rule.metric == "chemistry" and any(c.chemistry_kind != "standard" for c in cards))
        )
        actual = (
            None
            if missing
            else (
                [c.rating for c in cards]
                if rule.metric == "rating"
                else metric(rule, cards, challenge)
            )
        )
        passed = actual is not None and (
            all(compare(r, rule.op, rule.value) for r in actual)
            if rule.metric == "rating"
            else compare(actual, rule.op, rule.value)
        )
        checks.append({**rule.model_dump(), "actual": actual, "passed": passed})
    if challenge.card_level is not None:
        checks.append(
            {
                "metric": "card_level",
                "op": challenge.card_level_op,
                "value": challenge.card_level,
                "target": None,
                "text": "Qualité de chaque carte",
                "actual": dict(Counter(c.card_level for c in cards)),
                "passed": all(quality_matches(challenge, c) for c in cards),
            }
        )
    return checks


def eligible(challenge, pool):
    if len({c.key for c in pool}) != len(pool):
        raise ValueError("Les identifiants des candidats doivent être uniques.")
    rules = challenge.conditions
    need_score = any(r.metric == "item_score" for r in rules)
    need_club = any(r.metric in {"club", "clubs", "same_club", "chemistry"} for r in rules)
    return [
        c
        for c in pool
        if not c.protected
        and c.value is not None
        and (challenge.max_card_value is None or c.value <= challenge.max_card_value)
        and quality_matches(challenge, c)
        and (not need_score or c.item_score is not None)
        and (not need_club or c.club_id is not None)
        and (not any(r.metric == "rarity" for r in rules) or c.rare_type is not None)
        and (not any(r.metric == "quality" for r in rules) or c.card_level is not None)
        and (not any(r.metric == "chemistry" for r in rules) or c.chemistry_kind == "standard")
        and all(compare(c.rating, r.op, r.value) for r in rules if r.metric == "rating")
    ]


def validate(challenge: Challenge, pool: list[Candidate], team: list[Assignment]) -> list[str]:
    expected = len(challenge.positions) if challenge.mode == "squad" else len(team)
    if sorted(a.slot for a in team) != list(range(expected)) or len(team) > challenge.max_items:
        return ["Chaque emplacement doit être rempli une fois, dans la limite d'exemplaires."]
    by_key = {c.key: c for c in pool}
    if len(by_key) != len(pool):
        return ["Les identifiants des candidats doivent être uniques."]
    if any(a.candidate_key not in by_key for a in team):
        return ["La composition référence un candidat inconnu."]
    cards, errors = [by_key[a.candidate_key] for a in team], []
    if challenge.mode == "squad" and len({c.base_id for c in cards}) != len(cards):
        errors.append("Un même joueur apparaît plusieurs fois.")
    counts = Counter(a.candidate_key for a in team)
    if any(
        n > (1 if challenge.mode == "squad" else by_key[k].max_quantity) for k, n in counts.items()
    ):
        errors.append("La quantité disponible d'un candidat est dépassée.")
    for assignment, card in zip(team, cards, strict=True):
        if card.protected or card.value is None:
            errors.append(f"Carte protégée ou prix inconnu : {card.key}.")
        if (
            challenge.max_card_value is not None
            and card.value is not None
            and card.value > challenge.max_card_value
        ):
            errors.append(f"Valeur maximale par carte dépassée : {card.key}.")
        if challenge.mode == "squad" and not matches_position(
            challenge, card, challenge.positions[assignment.slot]
        ):
            errors.append(f"Poste incompatible : {card.key}.")
        if not quality_matches(challenge, card):
            errors.append(f"Qualité incompatible : {card.key}.")
    if any(c.value is None for c in cards):
        return errors
    if sum(c.value for c in cards if not c.owned) > challenge.budget:
        errors.append("Budget d'achat dépassé.")
    for check in condition_checks(challenge, cards):
        if not check["passed"]:
            errors.append(f"Condition non respectée : {check['text'] or check['metric']}.")
    return errors


def verification(challenge, pool, solution):
    if solution.status not in {"optimal", "feasible"}:
        return None
    errors = validate(challenge, pool, solution.assignments)
    if errors:
        raise ValueError("Vérification refusée : " + "; ".join(errors))
    by_key = {c.key: c for c in pool}
    cards = [by_key[a.candidate_key] for a in solution.assignments]
    checks = condition_checks(challenge, cards)
    purchase = sum(c.value for c in cards if not c.owned)
    checks.append(
        {
            "metric": "budget",
            "text": "Budget d'achat",
            "op": "max",
            "value": challenge.budget,
            "actual": purchase,
            "passed": purchase <= challenge.budget,
        }
    )
    if challenge.max_card_value is not None:
        maximum = max((c.value for c in cards), default=0)
        checks.append(
            {
                "metric": "max_card_value",
                "text": "Valeur maximale par carte",
                "op": "max",
                "value": challenge.max_card_value,
                "actual": maximum,
                "passed": maximum <= challenge.max_card_value,
            }
        )
    # La validation complète couvre aussi postes, quantités, protections et identités des joueurs.
    return {"valid": True, "checks": checks}


def result(challenge, pool, team, status, elapsed):
    errors = validate(challenge, pool, team)
    if errors:
        return SolverResult(status="unknown", errors=errors, elapsed_seconds=elapsed)
    by_key = {c.key: c for c in pool}
    cards = [by_key[a.candidate_key] for a in team]
    purchase = sum(c.value for c in cards if not c.owned)
    sacrifice = sum(c.value for c in cards if c.owned)
    return SolverResult(
        status=status,
        assignments=team,
        purchase_cost=purchase,
        sacrifice_value=sacrifice,
        total_cost=purchase + sacrifice,
        elapsed_seconds=elapsed,
    )


def recheck(report, pool):
    """Comparer une proposition enregistrée aux cartes et prix actuellement connus."""
    challenge = Challenge.model_validate(report["challenge"])
    solution = SolverResult.model_validate(report["solution"])
    previous = [Candidate.model_validate(c) for c in report["selected_candidates"]]
    errors = []
    if solution.status not in {"optimal", "feasible"}:
        errors.append("Aucune composition faisable à revérifier.")
    else:
        original = result(challenge, previous, solution.assignments, "feasible", 0)
        errors.extend(original.errors)
        if any(
            getattr(original, k) != getattr(solution, k)
            for k in ("total_cost", "purchase_cost", "sacrifice_value")
        ):
            errors.append("Les coûts enregistrés ne correspondent pas aux cartes proposées.")
        errors.extend(validate(challenge, pool, solution.assignments))
        before, current = {c.key: c for c in previous}, {c.key: c for c in pool}
        for key in {a.candidate_key for a in solution.assignments}:
            if key not in before or key not in current:
                continue  # Le vérificateur signale déjà les exemplaires ou versions disparus.
            old, new = before[key], current[key]
            if old.value != new.value:
                errors.append(f"Prix modifié : {key}, {old.value} → {new.value} crédits.")
            # Un relevé plus récent au même prix ne modifie pas la composition.
            ignored = {"observed_at", "value", "protected"}
            if old.model_dump(exclude=ignored) != new.model_dump(exclude=ignored):
                errors.append(f"Carte ou quantité modifiée : {key}.")
    return {
        "valid": not errors,
        "needs_recalculation": bool(errors),
        "errors": list(dict.fromkeys(errors)),
        "verification": None if errors else verification(challenge, pool, solution),
        "shopping_list": None if errors else shopping_list(challenge, pool, solution),
    }


def expression(rule, cards, used, model, challenge, ratings):
    name = rule.metric
    if name == "players":
        return sum(used)
    if name == "item_score":
        return challenge.score_progress + sum(
            c.item_score * n for c, n in zip(cards, used, strict=True)
        )
    if name in {"rare", "rarity", "quality", "rated", "nation", "league", "club"}:
        return sum(n for c, n in zip(cards, used, strict=True) if metric(rule, [c], challenge))
    if name == "team_rating":
        # 242 = 2 × 11² : calcul entier équivalent à la correction et à l'arrondi.
        total, excess = sum(ratings), []
        if challenge.position_mode == "any":
            by_rating = defaultdict(list)
            for card, selected in zip(cards, used, strict=True):
                by_rating[card.rating].append(selected)
            for rating, selected in by_rating.items():
                count = model.new_int_var(0, min(11, len(selected)), "rating_count")
                model.add(count == sum(selected))
                deviation = model.new_int_var(0, 1089, "rating_deviation")
                model.add_max_equality(deviation, [11 * rating - total, 0])
                contribution = model.new_int_var(0, 11 * 1089, "rating_contribution")
                model.add_multiplication_equality(contribution, [deviation, count])
                excess.append(contribution)
        else:
            for rating in ratings:
                value = model.new_int_var(0, 1089, "excess")
                model.add_max_equality(value, [11 * rating - total, 0])
                excess.append(value)
        grade = model.new_int_var(0, 99, "team_rating")
        model.add_division_equality(grade, 2 * (11 * total + sum(excess)) + 11, 242)
        return grade
    if name == "chemistry":
        levels = {}
        for field, thresholds in THRESHOLDS.items():
            groups = defaultdict(list)
            for c, n in zip(cards, used, strict=True):
                groups[getattr(c, field)].append(n)
            for key, values in groups.items():
                levels[field, key] = []
                for threshold in thresholds:
                    # Chaque seuil est lié au compte dans les deux sens.
                    flag = model.new_bool_var("threshold")
                    model.add(sum(values) >= threshold).only_enforce_if(flag)
                    model.add(sum(values) < threshold).only_enforce_if(flag.Not())
                    levels[field, key].append(flag)
        profiles = defaultdict(list)
        for c, n in zip(cards, used, strict=True):
            profiles[c.club_id, c.nation_id, c.league_id].append(n)
        contributions = []
        for profile, values in profiles.items():
            # Un profil commun partage ses points ; chaque joueur est plafonné à trois.
            level = model.new_int_var(0, 3, "chemistry")
            count = model.new_int_var(0, 11, "profile_count")
            contribution = model.new_int_var(0, 33, "contribution")
            model.add(count == sum(values))
            model.add_min_equality(
                level,
                [
                    3,
                    sum(
                        f
                        for field, key in zip(THRESHOLDS, profile, strict=True)
                        for f in levels[field, key]
                    ),
                ],
            )
            model.add_multiplication_equality(contribution, [level, count])
            contributions.append(contribution)
        return sum(contributions)
    # Compter des groupes distincts ou le plus grand groupe (même pays/ligue/club).
    field = {"nations": "nation_id", "leagues": "league_id", "clubs": "club_id"}.get(name)
    field = field or f"{name[5:]}_id"
    groups = defaultdict(list)
    for c, n in zip(cards, used, strict=True):
        groups[getattr(c, field)].append(n)
    if name.startswith("same_"):
        maximum = model.new_int_var(0, challenge.max_items, "largest_group")
        model.add_max_equality(maximum, [sum(g) for g in groups.values()] or [0])
        return maximum
    flags = []
    for group in groups.values():
        flag = model.new_bool_var("present")
        model.add(sum(group) >= 1).only_enforce_if(flag)
        model.add(sum(group) == 0).only_enforce_if(flag.Not())
        flags.append(flag)
    return sum(flags)


def priority_cost(value, purchases, tolerance):
    # Le demi-crédit sépare un écart strictement inférieur au seuil d'un écart égal.
    return 2 * value + max(0, 2 * tolerance - 1) * purchases


def solve(
    challenge: Challenge,
    pool: list[Candidate],
    *,
    seconds=5.0,
    prefer_low_rating=False,
    club_price_tolerance=0,
    minimize_card_ceiling=False,
) -> SolverResult:
    if not 0 < seconds <= 60:
        raise ValueError("Le délai doit être compris entre 0 et 60 secondes, zéro exclu.")
    start, cards, model = time.monotonic(), eligible(challenge, pool), cp_model.CpModel()
    if challenge.mode == "squad" and challenge.position_mode == "preferred":
        squad_positions = set(challenge.positions)
        cards = [c for c in cards if squad_positions.intersection(c.positions)]
    kept = {c.key for c in cards}
    excluded = [c.key for c in pool if c.key not in kept]
    choices, ratings = {}, []
    if challenge.mode == "score":
        # Les copies sont autorisées jusqu'à la quantité connue, jamais au-delà.
        used = [model.new_int_var(0, c.max_quantity, c.key) for c in cards]
    elif challenge.position_mode == "any":
        # Sans condition de poste, l'ordre des cartes n'a aucun effet sur la solution.
        used = [model.new_bool_var(c.key) for c in cards]
        model.add(sum(used) == len(challenge.positions))
        by_player = defaultdict(list)
        for card, selected in zip(cards, used, strict=True):
            by_player[card.base_id].append(selected)
        for variables in by_player.values():
            model.add_at_most_one(variables)
        ratings = [c.rating * selected for c, selected in zip(cards, used, strict=True)]
    else:
        by_slot, by_card, by_player = defaultdict(list), [[] for _ in cards], defaultdict(list)
        for i, card in enumerate(cards):
            for slot, position in enumerate(challenge.positions):
                if matches_position(challenge, card, position):
                    variable = model.new_bool_var(f"{i}_{slot}")
                    choices[i, slot] = variable
                    by_slot[slot].append((i, variable))
                    by_card[i].append(variable)
                    by_player[card.base_id].append(variable)
        previous_slot = {}
        for slot, position in enumerate(challenge.positions):
            model.add_exactly_one(v for i, v in by_slot[slot])
            ratings.append(sum(cards[i].rating * v for i, v in by_slot[slot]))
            # Deux postes identiques n'ont pas besoin d'explorer toutes les permutations.
            if position in previous_slot:
                previous = previous_slot[position]
                model.add(
                    sum(i * v for i, v in by_slot[previous]) < sum(i * v for i, v in by_slot[slot])
                )
            previous_slot[position] = slot
        for variables in by_player.values():
            model.add_at_most_one(variables)
        used = [sum(variables) for variables in by_card]
    model.add(sum(used) <= challenge.max_items)
    model.add(
        sum(c.value * n for c, n in zip(cards, used, strict=True) if not c.owned)
        <= challenge.budget
    )
    cache = {}
    for rule in challenge.conditions:
        if rule.metric == "rating":
            continue  # Les notes individuelles ont déjà filtré les candidats.
        key = rule.metric, tuple(rule.target) if isinstance(rule.target, list) else rule.target
        if key not in cache:
            cache[key] = expression(rule, cards, used, model, challenge, ratings)
        model.add(
            {
                "min": cache[key] >= rule.value,
                "max": cache[key] <= rule.value,
                "exact": cache[key] == rule.value,
            }[rule.op]
        )
    adjusted_costs = [priority_cost(c.value, int(not c.owned), club_price_tolerance) for c in cards]
    secondary = None
    if minimize_card_ceiling:
        primary = sum(cost * n for cost, n in zip(adjusted_costs, used, strict=True))
        secondary = model.new_int_var(0, max((c.value for c in cards), default=0), "max_card_value")
        for card, quantity in zip(cards, used, strict=True):
            if challenge.mode == "score":
                present = model.new_bool_var("card_used")
                model.add_min_equality(present, [quantity, 1])
                quantity = present
            model.add(secondary >= card.value * quantity)
    else:
        scale = (len(challenge.positions) if challenge.mode == "squad" else challenge.max_items) + 1
        cost = sum(
            ((adjusted * scale + int(c.is_rare)) * scale + int(not c.owned)) * n
            for c, n, adjusted in zip(cards, used, adjusted_costs, strict=True)
        )
        primary = cost
        if prefer_low_rating and challenge.mode == "squad" and challenge.position_mode == "any":
            primary, secondary = sum(ratings), cost

    def optimize(objective, time_limit):
        model.minimize(objective)
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = time_limit
        solver.parameters.num_search_workers = (
            4
            if len(cards) >= 300
            and any(r.metric in {"chemistry", "team_rating"} for r in challenge.conditions)
            else 1
        )
        status = solver.solve(model)
        if status == cp_model.MODEL_INVALID:
            raise ValueError(solver.solution_info())
        return solver, status

    solver, status = optimize(primary, seconds)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return SolverResult(
            status="infeasible" if status == cp_model.INFEASIBLE else "unknown",
            elapsed_seconds=time.monotonic() - start,
            excluded_keys=excluded,
        )
    if secondary is not None and status == cp_model.OPTIMAL:
        # Départager les solutions en conservant le premier optimum.
        model.add(primary == solver.value(primary))
        remaining = seconds - (time.monotonic() - start)
        status = cp_model.FEASIBLE  # Le second objectif doit encore être optimisé.
        if remaining > 0:
            cheaper, refined = optimize(secondary, remaining)
            if refined in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                solver, status = cheaper, refined
    if challenge.mode == "score" or challenge.position_mode == "any":
        keys = [c.key for c, n in zip(cards, used, strict=True) for _ in range(solver.value(n))]
        team = [Assignment(slot=i, candidate_key=k) for i, k in enumerate(keys)]
    else:
        team = sorted(
            [
                Assignment(slot=s, candidate_key=cards[i].key)
                for (i, s), v in choices.items()
                if solver.value(v)
            ],
            key=lambda a: a.slot,
        )
    outcome = result(
        challenge,
        pool,
        team,
        "optimal" if status == cp_model.OPTIMAL else "feasible",
        time.monotonic() - start,
    )
    outcome.excluded_keys = excluded
    return outcome


def greedy(challenge: Challenge, pool: list[Candidate]) -> SolverResult:
    start = time.monotonic()
    if challenge.mode == "score" and not validate(challenge, pool, []):
        return result(challenge, pool, [], "feasible", time.monotonic() - start)
    cards = sorted(
        eligible(challenge, pool),
        key=lambda c: (
            c.value / (c.item_score if challenge.mode == "score" else 1),
            c.is_rare,
            not c.owned,
            c.key,
        ),
    )
    team, used, purchase = [], set(), 0
    positions = challenge.positions if challenge.mode == "squad" else [None] * challenge.max_items
    for slot, position in enumerate(positions):
        if challenge.mode == "score" and team and not validate(challenge, pool, team):
            break
        card = next(
            (
                c
                for c in cards
                if (position is None or matches_position(challenge, c, position))
                and (
                    c.base_id not in used
                    if position
                    else sum(a.candidate_key == c.key for a in team) < c.max_quantity
                )
                and purchase + (0 if c.owned else c.value) <= challenge.budget
            ),
            None,
        )
        if card is None:
            return SolverResult(
                status="unknown",
                errors=["La sélection simple est bloquée."],
                elapsed_seconds=time.monotonic() - start,
            )
        team.append(Assignment(slot=slot, candidate_key=card.key))
        used.add(card.base_id)
        purchase += 0 if card.owned else card.value
    return result(challenge, pool, team, "feasible", time.monotonic() - start)


def shopping_list(challenge, pool, solution):
    if solution.status not in {"optimal", "feasible"}:
        return None
    if errors := validate(challenge, pool, solution.assignments):
        raise ValueError("Liste d'achats refusée : " + "; ".join(errors))
    by_key = {card.key: card for card in pool}
    quantities = Counter(a.candidate_key for a in solution.assignments)
    items = []
    for key, quantity in quantities.items():
        card = by_key[key]
        if card.owned:
            continue
        items.append(
            {
                **card.model_dump(
                    include={
                        "card_id",
                        "name",
                        "rating",
                        "positions",
                        "nation_id",
                        "league_id",
                        "club_id",
                        "card_level",
                        "is_rare",
                        "source_url",
                        "observed_at",
                    }
                ),
                "candidate_key": key,
                "quantity": quantity,
                "quoted_unit_price": card.value,
                "max_unit_price": card.value,
                "estimated_total": card.value * quantity,
                "slots": [a.slot for a in solution.assignments if a.candidate_key == key],
            }
        )
    # Chaque plafond reprend le prix retenu : la marge du budget n'est pas allouée plusieurs fois.
    cost = sum(item["estimated_total"] for item in items)
    return {
        "market": challenge.market,
        "items": items,
        "estimated_cost": cost,
        "remaining_budget": challenge.budget - cost,
    }


def alternatives(challenge, pool, solution, *, limit=2):
    """Recalculer toute l'équipe en écartant une version, au plus trois fois."""
    if not 0 <= limit <= 3:
        raise ValueError("Demander entre zéro et trois alternatives.")
    by_key = {c.key: c for c in pool}
    versions = list(dict.fromkeys(by_key[a.candidate_key].card_id for a in solution.assignments))
    proposals, seen = [], set()
    for card_id in versions[:limit]:
        outcome = solve(challenge, [c for c in pool if c.card_id != card_id], seconds=2)
        signature = tuple(a.candidate_key for a in outcome.assignments)
        if outcome.status in {"optimal", "feasible"} and signature not in seen:
            seen.add(signature)
            proposals.append(
                {
                    "excluded_card_id": card_id,
                    "solution": outcome.model_dump(),
                    "shopping_list": shopping_list(challenge, pool, outcome),
                    "verification": verification(challenge, pool, outcome),
                }
            )
    return proposals
