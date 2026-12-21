import { execFileSync } from 'node:child_process';
import { relative } from 'node:path';
export const mode = process.argv[2] || 'after';
if (!['after', 'before'].includes(mode)) throw Error('Use before or after');
export function source(path) {
  if (mode !== 'before') throw Error('Baseline sources only');
  return execFileSync(
    'git',
    [
      'show',
      'f79d79f4252979d26ccf73f5b9b3f42134ca9eea:examples/genealogy-service/apps/web/' + path,
    ],
    { encoding: 'utf8', timeout: 10000, windowsHide: true },
  );
}
export const plugins =
  mode === 'before'
    ? [
        {
          name: 'original-tree',
          setup(build) {
            build.onLoad({ filter: /[\\/]src[\\/]tree[\\/]/ }, ({ path }) => ({
              contents: source(relative(process.cwd(), path).replaceAll('\\', '/')),
              loader: path.endsWith('tsx') ? 'tsx' : 'ts',
            }));
          },
        },
      ]
    : [];
