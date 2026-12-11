project('basic-convert',
        ['c', 'cpp', 'rust'],
        license : 'MIT',
        meson_version : '>= 1.4.0',
        default_options : [
          'buildtype=debugoptimized',
          'b_ndebug=if-release',
          'c_std=c11',
          'cpp_std=c++17',
          'rust_std=2021',
          'build.rust_std=2021',
        ],
)

cc = meson.get_compiler('c')
cpp = meson.get_compiler('cpp')

cc.check_header('pthread_np.h')
cc.has_header_symbol('errno.h', 'program_invocation_name')
cc.has_function('qsort_s')
cc.has_function_attribute('optimize')

code_bsd = '''#include <stdlib.h>
void cb(void *a, const void *b, const void *c) {}
int main(void) { qsort_r(0, 0, 0, 0, cb); return 0; }
'''
cpp.links(code_bsd, name: 'BSD qsort_r')


inc = include_directories('include')

commonlib = static_library('commonlib', 'common.c', include_directories: inc)

simplelib_srcs = ['main.c']
simplelib_c_args = []

if get_option('platforms') == 'android'
  simplelib_srcs += ['platform_android.c']
  if host_machine.system() == 'android'
    simplelib_srcs += ['android_only.c']
  endif
endif

if get_option('perfetto')
  simplelib_srcs += ['perfetto.c']
endif

if not (host_machine.system() == 'android' and host_machine.cpu_family() == 'aarch64')
  simplelib_c_args += ['-DNO_ARM64_ANDROID']
endif

if get_option('embedded')
  simplelib_c_args += ['-DEMBEDDED_ONLY']
endif

shared_library('simplelib', simplelib_srcs,
  c_args: simplelib_c_args,
  include_directories: inc,
  link_with: commonlib
)

if host_machine.system() == 'android' and get_option('platforms') == 'android'
  static_library('android_gralloc', 'gralloc.c')
endif

if get_option('embedded')
  static_library('embedded_only', 'embedded.c')
endif

subdir('subdir2')
subdir('subdir1')
subdir('subdir3')
subdir('subdir4')
subdir('subdir5')
