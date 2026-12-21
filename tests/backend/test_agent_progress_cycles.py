import pytest

from jiuri.agent_runtime import ReadOnlyProgress


@pytest.mark.parametrize('period', [1, 2, 3])
def test_repeated_read_cycle_stops_on_third_identical_round(period):
    progress = ReadOnlyProgress()
    for index in range(period * 3):
        tool = 'read-' + str(index % period)
        stopped = progress.observe(tool, {'version': 1}, {'ok': True, 'result': {'value': index % period}}, True)
        assert stopped == (index == period * 3 - 1)


@pytest.mark.parametrize('change', ['args', 'result'])
def test_changed_observation_does_not_stop_progress(change):
    progress = ReadOnlyProgress()
    for index in range(40):
        args = {'revision': index if change == 'args' else 0}
        result = {'ok': True, 'result': {'progress': index if change == 'result' else 0}}
        assert not progress.observe('observe', args, result, True)
    assert len(progress.observations) == 9


@pytest.mark.parametrize('read_only,ok', [(False, True), (True, False)])
def test_mutation_or_failed_read_breaks_cycle(read_only, ok):
    progress = ReadOnlyProgress()
    result = {'ok': True, 'result': {'value': 1}}
    assert not progress.observe('read', {}, result, True)
    assert not progress.observe('read', {}, result, True)
    assert not progress.observe('change', {}, {'ok': ok, 'result': {}}, read_only)
    assert not progress.observe('read', {}, result, True)
    assert not progress.observe('read', {}, result, True)
