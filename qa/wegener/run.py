# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs only on GitHub Actions; native baseline/head checks, never a device test."""
from pathlib import Path
import hashlib,json,os,subprocess as sp,sys,time
ROOT=Path.cwd()
QA=ROOT/'qa/wegener'
PLAN=json.loads((QA/'manifest.json').read_text())
LOGS=Path(os.environ['RUNNER_TEMP'])/'wegener-results'
LOGS.mkdir(exist_ok=True)
assert os.environ.get('GITHUB_ACTIONS')=='true', 'Build/test execution is GitHub Actions only'


def run(args,label,expected=True):
    started=time.monotonic()
    with (LOGS/(label+'.log')).open('wb') as log:
        child=sp.Popen([str(a) for a in args],stdout=sp.PIPE,stderr=sp.STDOUT)
        for line in iter(child.stdout.readline,b''):
            sys.stdout.buffer.write(line);sys.stdout.buffer.flush();log.write(line)
        rc=child.wait()
    record=dict(label=label,args=[str(x) for x in args],returncode=rc,seconds=time.monotonic()-started)
    (LOGS/(label+'.json')).write_text(json.dumps(record,indent=2)+'\n')
    if expected:assert rc==0,record
    else:assert rc!=0,('negative control unexpectedly passed',record)
    return rc


def git(*a):return sp.check_output(['git',*a]).decode().strip()


def verify(n,head):
    p=PLAN[str(n)]
    for f in p['files']:
        assert git('hash-object',f['path'])==f['new' if head else 'old'],(n,head,f['path'])
    patch=QA/'patches'/f'{n}.patch'
    assert hashlib.sha256(patch.read_bytes()).hexdigest()==p['patch_sha256']


def restore(n):
    files=[f['path'] for f in PLAN[str(n)]['files']]
    sp.run(['git','restore','--source=HEAD','--worktree','--',*files],check=True)


def apply(n):
    verify(n,False)
    sp.run(['git','apply','--whitespace=error',str(QA/'patches'/f'{n}.patch')],check=True)
    verify(n,True)


def host(n):
    test={3027:'a_heap_texture_size_query_is_answered_on_ring_0',3032:'a_library_s_chunks_keep_no_more_than_came'}[n]
    cmd=['cargo','test','-p','reims-vgpu','--no-default-features','--features','testkit','--lib',test,'--','--nocapture']
    verify(n,False)
    run(cmd,f'{n}-base')
    apply(n)
    run(cmd,f'{n}-head')
    # The sizing regression must actually distinguish the old waiting behavior.
    if n==3027:
        prod='crates/reims-vgpu/src/graphics.rs'
        sp.run(['git','restore','--source=HEAD','--worktree','--',prod],check=True)
        run(cmd,f'{n}-negative-wait',False)
    restore(n)


def deferred():
    n=3012
    src='guest/kext/tests/deferred_answers_test.cpp'
    for phase in ('base','head'):
        if phase=='head':apply(n)
        else:verify(n,False)
        binary=LOGS/('deferred-'+phase)
        run(['clang++','-std=c++17','-O1','-g','-Wall','-Wextra','-Werror','-fsanitize=address,undefined',
             '-fno-omit-frame-pointer','-Iguest/kext/src','-Icrates/reims-vgpu-graphics/include',src,'-o',binary],f'3012-{phase}-build')
        run([binary],f'3012-{phase}')
    restore(n)


def selector(n,phase):
    file=ROOT/'guest/bundle/tests/shell_tests.mm'
    text=file.read_text()
    marker='\tg_self = argv[0];'
    assert text.count(marker)==1
    if n==3021:
        calls='\t\t\ttest_texture_cpu_copies();\n\t\t\ttest_buffer_texture_copies_past_the_length_reach_the_tail();\n\t\t\trgfxPoolLessTests();\n'
    else:
        calls='\t\t\ttest_reply_reader_arm();\n\t\t\ttest_completion_thread_runs_handlers();\n'
        if phase=='head':calls+='\t\t\ttest_completion_thread_releases_readers_before_wait();\n'
    branch=('\n\tif (argc == 2 && std::strcmp(argv[1], "--wegener") == 0) {\n\t\t@autoreleasepool {\n'+calls+
            '\t\t}\n\t\tstd::printf("Wegener native selected checks: OK (%d checks)\\n", g_checks.load());\n\t\treturn 0;\n\t}\n')
    file.write_text(text.replace(marker,marker+branch,1))
    # Only a test selector is added in QA, not in a product patch.
    (LOGS/f'{n}-{phase}-selector.json').write_text(json.dumps(dict(path=str(file.relative_to(ROOT)),
        purpose='invoke unchanged real native test bodies only',sha256=hashlib.sha256(file.read_bytes()).hexdigest()),indent=2)+'\n')


def bundle(n):
    run(['xcodebuild','-version'],f'{n}-xcode')
    run(['xcrun','--sdk','macosx','--show-sdk-version'],f'{n}-sdk')
    for phase in ('base','head'):
        if phase=='head':apply(n)
        else:verify(n,False)
        selector(n,phase)
        arch=os.uname().machine
        target='build/wegener/shell_tests'
        run(['make','-C','guest/bundle','-j3',f'ARCH={arch}','BUILD=build/wegener',target],f'{n}-{phase}-build')
        run([ROOT/'guest/bundle'/target,'--wegener'],f'{n}-{phase}')
        restore(n)


case=sys.argv[1]
try:
    if case=='host':
        host(3032);host(3027)
    elif case=='3012':deferred()
    else:bundle(int(case))
finally:
    (LOGS/'source-diff.txt').write_bytes(sp.check_output(['git','diff','--stat']))
