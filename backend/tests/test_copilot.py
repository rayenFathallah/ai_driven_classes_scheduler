import pytest

from app.copilot import service
from app.copilot.providers.heuristic import find_target
from app.copilot.schema import CopilotContext, Draft, DraftOperation
from app.core.errors import ConflictError
from app.domain.models import ClassGroup, Requirement, Room, Roster, ScheduleMode, Teacher
from app.services import constraints as constraint_service
from app.services import roster as roster_service
from tests.conftest import SCHOOL


@pytest.fixture
def school(repo):
    teachers = [Teacher(id="t14", code="T14", full_name="Sami Gharbi"),
                Teacher(id="t2", code="T02", full_name="Amira Trabelsi"),
                Teacher(id="t3", code="T03", full_name="Olfa Trabelsi")]
    groups = [ClassGroup(id="g1", grade_level="3eme", class_name="3ème Math 1", student_count=25)]
    rooms = [Room(id="r1", name="Salle 1"), Room(id="r12", name="Salle 12")]
    lessons = [Requirement(id=f"l{t.id}", class_group_id="g1", subject_name="Physique", teacher_id=t.id)
               for t in teachers]
    roster_service.replace_roster(repo, SCHOOL, Roster(), Roster(teachers=teachers, class_groups=groups,
                                                                 rooms=rooms, requirements=lessons))
    return repo


def propose(repo, text, **kwargs):
    return service.propose(repo, SCHOOL, text, ScheduleMode.STANDARD, **kwargs)


def only_rule(proposal) -> dict:
    assert len(proposal.operations) == 1, (proposal.clarification, proposal.warnings)
    return proposal.operations[0]["rule"]


@pytest.mark.parametrize("text", [
    "Block Teacher #14 on Tue 08:00-10:00",
    "M. Gharbi ne peut pas enseigner le mardi de 8h à 10h",
    "Sami Gharbi ma ynajemch nhar el tlata mel 8 lel 10",
    "الأستاذ Sami Gharbi ما ينجمش يقري نهار الثلاثاء من 8 ل 10",
    "T14 is not available on Tuesday from 8 to 10",
])
def test_the_same_block_in_four_languages(school, text):
    rule = only_rule(propose(school, text))
    assert rule["type"] == "BLOCK_TIME" and rule["is_hard"]
    assert rule["params"] == {"target_type": "TEACHER", "target_id": "t14", "days": [2],
                              "start_time": "08:00", "end_time": "10:00"}


@pytest.mark.parametrize("text,room_type", [
    ("Bloquer le labo SVT lundi matin", "LAB_SCIENCE"),
    ("Block the science lab on Monday morning", "LAB_SCIENCE"),
    ("Bloquer les laboratoires de technologie lundi matin", "LAB_TECH"),
    ("Block the technical labs on Monday morning", "LAB_TECH"),
    ("Block the computer science lab on Monday morning", "LAB_INFO"),
    ("Bloquer le labo de sciences physiques lundi matin", "LAB_PHYSICS"),
])
def test_block_lab_types(school, text, room_type):
    rule = only_rule(propose(school, text))
    assert rule["type"] == "BLOCK_TIME" and rule["is_hard"]
    assert rule["params"] == {"target_type": "ROOM_TYPE", "target_id": room_type, "days": [1],
                              "start_time": None, "end_time": "12:00"}


def test_lab_type_is_more_specific_than_a_subject_but_not_a_named_room():
    context = CopilotContext(subjects=["SVT", "Technologie"], rooms=[{"name": "Labo SVT 2"}])
    assert find_target("labo svt 2", context) == ("ROOM", "Labo SVT 2")
    assert find_target("labo svt", context) == ("ROOM_TYPE", "LAB_SCIENCE")
    assert find_target("labo de technologie", context) == ("ROOM_TYPE", "LAB_TECH")
    assert find_target("svt", context) == ("SUBJECT", "SVT")


def test_preferences_are_soft_and_pm_times_are_understood(school):
    rule = only_rule(propose(school, "Amira Trabelsi préfère éviter les cours après 4pm"))
    assert not rule["is_hard"]
    assert rule["params"]["start_time"] == "16:00" and rule["params"]["end_time"] is None


@pytest.mark.parametrize("text,kind,expected", [
    ("Pas plus de 6 heures par jour pour les profs", "MAX_DAILY_SLOTS", {"target_id": None, "max_slots": 6}),
    ("3ème Math 1: maximum 3 heures d'affilée", "MAX_CONSECUTIVE", {"target_id": "3ème Math 1", "max_slots": 3}),
    ("Sami Gharbi veut une journée libre", "MIN_FREE_DAYS", {"target_id": "t14", "days_count": 1}),
    ("Salle 12 indisponible vendredi", "BLOCK_TIME", {"target_id": "r12", "days": [5]}),
])
def test_other_rule_shapes(school, text, kind, expected):
    rule = only_rule(propose(school, text))
    assert rule["type"] == kind
    assert expected.items() <= rule["params"].items()


def test_nothing_changes_until_approval_then_exactly_once(school):
    proposal = propose(school, "Block T14 on Tuesday 08:00-10:00")
    assert constraint_service.load_rules(school, SCHOOL) == []
    assert proposal.diff[0]["action"] == "add" and "2 slot(s)" in proposal.diff[0]["detail"]
    service.approve(school, SCHOOL, proposal.id)
    assert len(constraint_service.load_rules(school, SCHOOL)) == 1
    with pytest.raises(ConflictError):
        service.approve(school, SCHOOL, proposal.id)
    again = propose(school, "Block T14 on Tuesday 08:00-10:00")
    assert again.operations == [] and "Already in place" in again.warnings[0]


def test_rejected_proposals_change_nothing(school):
    proposal = propose(school, "Block T14 on Monday")
    service.reject(school, SCHOOL, proposal.id)
    assert constraint_service.load_rules(school, SCHOOL) == []


@pytest.mark.parametrize("text,fragment", [
    ("M. Trabelsi ne peut pas le lundi", "several teachers"),
    ("Mme Dridi ne peut pas le lundi", "No teacher named"),
    ("M. Gharbi mardi", "should this time be blocked"),
    ("Please make the timetable nicer", "could not find"),
])
def test_unclear_requests_become_questions(school, text, fragment):
    proposal = propose(school, text)
    assert proposal.operations == []
    assert fragment in proposal.clarification


class FakeModel:
    name = "fake-llm"

    def __init__(self, *operations):
        self.draft = Draft(operations=list(operations))

    def parse(self, text, context):
        return self.draft


class Broken:
    name = "broken"

    def parse(self, text, context):
        raise TimeoutError


def test_model_output_is_strictly_validated(school):
    proposal = propose(school, "anything", chain=[FakeModel(
        DraftOperation(action="ADD_RULE", rule_type="BLOCK_TIME", target_type="TEACHER", target="Ghost",
                       days=[1]),
        DraftOperation(action="ADD_RULE", rule_type="BLOCK_TIME", target_type="TEACHER", target="T14", days=[9]),
        DraftOperation(action="ADD_RULE", rule_type="BLOCK_TIME", target_type="TEACHER", target="T14",
                       days=[1], start_time="25:00"),
        DraftOperation(action="REMOVE_RULE", rule_id="does-not-exist"),
        DraftOperation(action="SET_WEIGHT", weight_name="__class__", weight_value=1),
        DraftOperation(action="SET_WEIGHT", weight_name="teacher_gap", weight_value=-5),
    )])
    assert proposal.operations == []
    assert proposal.clarification


def test_weight_change_and_rule_removal_through_approval(school):
    rule = constraint_service.create_rule(school, SCHOOL, {
        "type": "MIN_FREE_DAYS", "params": {"target_id": "t14", "days_count": 1}})
    proposal = propose(school, "x", chain=[FakeModel(
        DraftOperation(action="SET_WEIGHT", weight_name="teacher_gap", weight_value=20),
        DraftOperation(action="REMOVE_RULE", rule_id=rule["id"]))])
    service.approve(school, SCHOOL, proposal.id)
    assert constraint_service.get_weights(school, SCHOOL, ScheduleMode.STANDARD).teacher_gap == 20
    assert constraint_service.load_rules(school, SCHOOL) == []


def test_falls_back_to_the_next_provider(school):
    from app.copilot.providers.heuristic import HeuristicProvider

    proposal = propose(school, "Block T14 on Monday", chain=[Broken(), HeuristicProvider()])
    assert proposal.provider == "offline-parser" and proposal.operations and proposal.warnings
