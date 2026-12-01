"""Exact non-dominance with inclusive constraints; browser engine is self-contained."""
from itertools import groupby
import math

PARETO_EXPLANATION = 'one_front_dominator'


def evaluate_criteria(rows, settings):
    """Apply feasibility checks and normalize all active objectives to minimization."""
    result = []
    active = [s for s in settings if s.get('role') in ('objective', 'constraint')]
    for row in rows:
        reasons, vector = [], []
        if row.get('eligible') is False:
            reasons.append(row.get('error') or 'No successful docking for the selected protocol')
        for setting in active:
            key = setting['key']
            value = row.get('values', {}).get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                reasons.append(f'{key}: no numeric value')
                continue
            if setting.get('min') is not None and value < setting['min']:
                reasons.append(f'{key}: below the lower threshold')
            if setting.get('max') is not None and value > setting['max']:
                reasons.append(f'{key}: above the upper threshold')
            if setting['role'] == 'objective':
                direction = setting.get('direction', 'min')
                if direction == 'range':
                    low, high = setting.get('low'), setting.get('high')
                    if low is None or high is None or not math.isfinite(low) or not math.isfinite(high) or low > high:
                        raise ValueError(f'{key}: invalid target range')
                    vector.append(max(low - value, 0, value - high))
                elif direction in ('min', 'max'):
                    vector.append(value if direction == 'min' else -value)
                else:
                    raise ValueError(f'{key}: invalid direction')
        result.append({'id': row['id'], 'reasons': reasons, 'vector': vector, 'dominators': [], 'front': False})
    return result


def mark_pareto_front(decisions):
    """Mark the exact front and keep one deterministic witness per dominated row."""
    vector = lambda row: row['vector']
    feasible = sorted((r for r in decisions if not r['reasons'] and r['vector']), key=vector)
    front = []
    # In lexicographic order, a later distinct vector cannot dominate an earlier
    # one. By transitivity only front vectors need to be considered. Group equal
    # vectors so ties all receive the same decision and never dominate each other.
    for values, tied_rows in groupby(feasible, key=vector):
        first = next(tied_rows)
        witness = next((r for r in front if all(a <= b for a, b in zip(vector(r), values))), None)
        if witness is None:
            front.append(first)
            first['front'] = True
            for row in tied_rows:
                row['front'] = True
        else:
            first['dominators'] = [witness['id']]
            for row in tied_rows:
                row['dominators'] = [witness['id']]


def select_pareto(rows, settings):
    decisions = evaluate_criteria(rows, settings)
    mark_pareto_front(decisions)
    return decisions


PARETO_JS = r'''
const Pareto = (() => {
  const finite = x => typeof x === 'number' && Number.isFinite(x);
  function select(rows, settings) {
    const active = settings.filter(s => ['objective','constraint'].includes(s.role));
    const result = rows.map(row => {
      const reasons = [], vector = [];
      if(row.eligible === false) reasons.push(row.error || 'No successful docking for the selected protocol');
      for(const s of active) {
        const v = row.values[s.key];
        if(!finite(v)) { reasons.push(s.key+': no numeric value'); continue; }
        if(s.min !== null && s.min !== undefined && v < s.min) reasons.push(s.key+': below the lower threshold');
        if(s.max !== null && s.max !== undefined && v > s.max) reasons.push(s.key+': above the upper threshold');
        if(s.role === 'objective') {
          if(s.direction === 'range') {
            if(!finite(s.low) || !finite(s.high) || s.low > s.high) throw Error(s.key+': enter a valid target range');
            vector.push(Math.max(s.low-v,0,v-s.high));
          } else if(['min','max'].includes(s.direction)) vector.push(s.direction==='max' ? -v : v);
          else throw Error(s.key+': unknown direction');
        }
      }
      return {id:row.id,reasons,vector,dominators:[],front:false};
    });
    function compare(a, b) {
      for(let i=0;i<a.length;i++) {
        if(a[i]<b[i]) return -1;
        if(a[i]>b[i]) return 1;
      }
      return 0;
    }
    const feasible = result.filter(r=>!r.reasons.length && r.vector.length)
                           .sort((a,b)=>compare(a.vector,b.vector));
    const front = [];
    let previous = null, witness;
    // Match the Python sweep: test each distinct vector against the front.
    for(const row of feasible) {
      if(previous===null || compare(previous,row.vector)!==0) {
        witness=front.find(o=>o.vector.every((v,i)=>v<=row.vector[i]));
        if(witness===undefined) front.push(row);
        previous=row.vector;
      }
      row.front=witness===undefined;
      if(!row.front) row.dominators=[witness.id];
    }
    return result;
  }
  return {select,finite};
})();
if(typeof module !== 'undefined') module.exports = Pareto;
'''
