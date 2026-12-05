from pathlib import Path
import shutil
import subprocess
import pytest
ROOT=Path(__file__).resolve().parents[1]
@pytest.fixture(scope='module',params=[0,1])
def native(request,tmp_path_factory):
 source=ROOT/'tests/meshticulum_bench_native';out=tmp_path_factory.mktemp('train32')/'native'
 subprocess.run(['clang++','-std=c++17','-Wall','-Wextra','-Werror','-fsanitize=address,undefined','-g',f'-DMTBENCH_NATIVE_PROFILE={request.param}','-I',str(source),str(source/'train32.cpp'),'-o',str(out)],check=True,capture_output=True,text=True)
 return out
@pytest.mark.parametrize('mode',['capability','late_budget','cancel','thirtytwo'])
def test_exact_native_train32_original_limits(native,mode):
 result=subprocess.run([str(native),mode],capture_output=True,timeout=10)
 assert result.returncode==0,result.stderr.decode()


@pytest.fixture(scope='module',params=[0,1])
def fast_native(request,tmp_path_factory):
 root=tmp_path_factory.mktemp('train32-fast')
 tests=root/'tests/meshticulum_bench_native'
 firmware=root/'firmware/meshticulum-bench'
 tests.parent.mkdir()
 firmware.parent.mkdir()
 shutil.copytree(ROOT/'tests/meshticulum_bench_native',tests)
 shutil.copytree(ROOT/'firmware/meshticulum-bench',firmware)
 subprocess.run(
     ['/usr/bin/patch','-p1','-F0','-i',
      str(firmware/'fast-turn-end.patch')],
     cwd=firmware,check=True,capture_output=True,text=True)
 out=root/'native'
 subprocess.run(
     ['clang++','-std=c++17','-Wall','-Wextra','-Werror',
      '-fsanitize=address,undefined','-g',
      f'-DMTBENCH_NATIVE_PROFILE={request.param}','-I',str(tests),
      str(tests/'train32.cpp'),'-o',str(out)],
     check=True,capture_output=True,text=True)
 return out


def test_exact_native_fast_turn_limits(fast_native):
 result=subprocess.run([str(fast_native),'fast_turn'],capture_output=True,timeout=10)
 assert result.returncode==0,result.stderr.decode()
