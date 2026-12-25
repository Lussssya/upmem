#!/usr/bin/env python3
"""Controlled interval matrix: separate diagnostic counters from performance runs."""
import argparse
import csv
import json
import os
import re
from pathlib import Path
import shutil
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "metadata_upimulator_search"))
from decode_result import f32, read_fvecs, read_upload_days
from test_statistics import verify_run

INTERVALS = [0, 1, 4, 8, 16, 32]


def expected_counts(query, vectors, interval, k):
    best, pruned, evaluated = [], 0, 0
    for position, vector in enumerate(vectors):
        distance, stopped = f32(0), False
        step = interval or 128
        for block in range(0, 128, step):
            for d in range(block, block + step):
                difference = f32(query[d] - vector[d])
                distance = f32(distance + f32(difference * difference))
            evaluated += step
            if interval and block + step < 128 and len(best) == k and distance > best[-1][0]:
                pruned += 1
                stopped = True
                break
        if not stopped:
            best = sorted(best + [(distance, position)])[:k]
    return pruned, evaluated


def run(command, log, env=None):
    with log.open('w') as output:
        status = subprocess.run(command, env=env, stdout=output, stderr=subprocess.STDOUT)
    if status.returncode:
        raise RuntimeError(f"command failed; inspect {log}\n{log.read_text()[-3000:]}")
    return log.read_text()


def fixtures(directory):
    dataset = ROOT / "datasets/siftsmall"
    base = (dataset / "siftsmall_base.fvecs").read_bytes()
    queries = read_fvecs(dataset / "siftsmall_query.fvecs")
    days = read_upload_days(ROOT / "metadata/upload_dates.csv", 10000)
    ids = [i for i, day in enumerate(days) if day >= 9998]
    result = {}
    for name in ["prune", "tie"]:
        target = directory / name
        target.mkdir(parents=True, exist_ok=True)
        data = bytearray(base)
        for n, base_id in enumerate(ids):
            vector = list(queries[42])
            if name == "prune" and n == 1:
                vector[0] += 1000
            data[base_id*516+4:(base_id+1)*516] = struct.pack('<128f', *vector)
        (target / "siftsmall_base.fvecs").write_bytes(data)
        shutil.copy2(dataset / "siftsmall_query.fvecs", target)
        result[name] = target
    return result


def functional(output, fixture, results):
    days = read_upload_days(ROOT / "metadata/upload_dates.csv", 10000)
    from datetime import date
    normal = ROOT / "datasets/siftsmall"
    cases = [("sift18",normal,0,"2027-05-01",5,0), ("sift503",normal,17,"2026-01-01",5,0),
             ("empty",normal,0,"2027-05-19",5,0), ("pipeline-empty",normal,0,"2027-05-19",5,7), ("fewer",normal,42,"2027-05-17",5,0),
             ("q99",normal,99,"2027-05-01",3,0), ("pipeline",normal,17,"2026-01-01",5,128),
             ("prune",fixture['prune'],42,"2027-05-17",1,0),
             ("tie",fixture['tie'],42,"2027-05-17",1,0),
             ("fixture-fewer",fixture['prune'],42,"2027-05-17",5,0),
             ("local-threshold",fixture['prune'],42,"2027-05-17",1,1)]
    matrices = {path:read_fvecs(path/'siftsmall_base.fvecs') for path in [normal,*fixture.values()]}
    queries = read_fvecs(normal/'siftsmall_query.fvecs')
    environment = dict(os.environ, UPMEM_HOME='/home/vboxuser/pim/upmem-sdk', UPMEM_PROFILE_BASE='backend=simulator')
    baseline_neighbors = {}
    for interval in INTERVALS:
        for counters in [0,1]:
            variant = f"i{interval}-c{counters}"
            run(['make','-C',str(ROOT/'metadata_dpu_search'),f'PRUNE_INTERVAL={interval}',f'PRUNE_COUNTERS={counters}'],output/(variant+'-build.log'))
            build = ROOT/'metadata_dpu_search/build'
            if interval or counters: build = build / f'prune-{interval}-count-{counters}'
            host = build/'metadata_dpu_search'
            run([str(host),'--self-test'],output/(variant+'-self.log'),environment)
            for name,dataset,query,threshold,k,batch in cases:
                prefix = output / f'{variant}-{name}'
                command = [str(host),'--dataset-dir',str(dataset),'--query-id',str(query),'--min-date',threshold,'--k',str(k),'--stats-file',str(prefix)+'.csv']
                if batch: command += ['--pipeline','--batch-size',str(batch)]
                text = run(command,Path(str(prefix)+'.log'),environment)
                subprocess.run(['python3',str(ROOT/'metadata_dpu_search/verify_result.py'),'--dataset-dir',str(dataset),'--stats-file',str(prefix)+'.csv'],input=text,text=True,stdout=subprocess.DEVNULL,check=True)
                metrics = {r['metric']:r['value'] for r in csv.DictReader(Path(str(prefix)+'.csv').open())}
                minimum = (date.fromisoformat(threshold)-date(2000,1,1)).days
                selected = [i for i,day in enumerate(days) if day >= minimum]
                vectors = [matrices[dataset][i] for i in selected]
                if counters:
                    size = batch or max(1,len(vectors))
                    counts = [expected_counts(queries[query],vectors[a:a+size],interval,k) for a in range(0,len(vectors),size)]
                    expected = tuple(sum(c[j] for c in counts) for j in [0,1])
                    actual = tuple(int(float(metrics[key])) for key in ['pruned_candidates','dimensions_evaluated'])
                    assert actual == expected,(variant,name,actual,expected)
                    if name=='prune' and interval: assert actual==(1,128+interval)
                    if name in ['tie','fixture-fewer','local-threshold']: assert actual==(0,256)
                results.append({'backend':'functional','case':name,'interval':interval,'instrumented':bool(counters),'metrics':metrics,'csv':str(prefix)+'.csv'})
            print('functional',variant,'PASS',flush=True)
            (output/'summary.json').write_text(json.dumps(results,indent=2)+'\n')


def cycle(output, fixture, results, simulator):
    run([str(ROOT/'metadata_upimulator_search/install.sh'),str(simulator)],output/'install.log')
    for interval in INTERVALS:
        for counters in [0,1]:
            cases = [('sift2',ROOT/'datasets/siftsmall',2),('prune',fixture['prune'],2)]
            if counters: cases += [('sift1',ROOT/'datasets/siftsmall',1),('tie',fixture['tie'],2)]
            for name,dataset,count in cases:
                environment = dict(os.environ,SIFT_DATASET_DIR=str(dataset))
                log = output/f'go-i{interval}-c{counters}-{name}.log'
                text = run([str(simulator/'run_sift_metadata_search.sh'),'--query-id','42','--min-date','2027-05-17','--candidates',str(count),'--prune-interval',str(interval),'--prune-counters',str(counters)],log,environment)
                report = Path(next(line.split(': ',1)[1] for line in text.splitlines() if line.startswith('Statistics JSON: ')))
                verify_run(report)
                result = json.loads(report.read_text())
                pruning = result['pruning']
                assert pruning['interval']==interval and pruning['instrumented']==bool(counters)
                if counters and name=='prune' and interval:
                    assert pruning['pruned_candidates']==1 and pruning['dimensions_evaluated']==128+interval
                if counters and name in ['tie','sift2','sift1']:
                    assert pruning['pruned_candidates']==0 and pruning['dimensions_evaluated']==128*count
                results.append({'backend':'cycle','case':name,'interval':interval,'instrumented':bool(counters),'result':str(report),'data':result})
                print('cycle',interval,counters,name,'PASS',flush=True)
                (output/'summary.json').write_text(json.dumps(results,indent=2)+'\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend',choices=['functional','cycle','all'],default='all')
    parser.add_argument('--simulator',type=Path,default=Path('/home/vboxuser/pim/upimulator/golang/uPIMulator'))
    args = parser.parse_args()
    output = ROOT/'metadata_dpu_search/build/pruning_validation'
    output.mkdir(parents=True,exist_ok=True)
    fixture = fixtures(output/'fixtures')
    results = []
    if args.backend in ['functional','all']: functional(output,fixture,results)
    if args.backend in ['cycle','all']: cycle(output,fixture,results,args.simulator)
    (output/'summary.json').write_text(json.dumps(results,indent=2)+'\n')
    print('All selected pruning configurations passed; performance rows have instrumentation disabled.',flush=True)


if __name__=='__main__':
    main()
