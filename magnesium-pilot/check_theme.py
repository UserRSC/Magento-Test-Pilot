"""Read-only static checks for a checked-out Hyva theme. No npm or shell commands."""
import sys, json, shlex
from pathlib import Path

def inspect(folder):
    package=json.loads((folder/'package.json').read_text())
    lock=json.loads((folder/'package-lock.json').read_text())
    declared=package.get('dependencies',{})
    locked=lock.get('packages',{}).get('',{}).get('dependencies',{})
    scripts=package.get('scripts',{})
    build=shlex.split(scripts.get('build',''))
    def argument(name):
        return build[build.index(name)+1] if name in build[:-1] else None
    return {
        'Tailwind 4 declared': declared.get('tailwindcss','').lstrip('~^').startswith('4.'),
        'Direct runtime dependency ranges agree with lockfile':bool(declared) and declared==locked,
        'Lifecycle generates Hyva sources and tokens': scripts.get('prebuild')=='npm run generate'
            and scripts.get('generate')=='npx hyva-sources && npx hyva-tokens',
        'Build references existing Tailwind source': argument('-i')=='tailwind-source.css'
            and (folder/'tailwind-source.css').is_file(),
        'Minified theme output configured': argument('-o')=='../css/styles.css' and '--minify' in build,
    }

if __name__=='__main__':
    if len(sys.argv)!=2: sys.exit("Usage: python3 check_theme.py path/to/web/tailwind")
    try: checks=inspect(Path(sys.argv[1]))
    except (OSError,ValueError,KeyError) as e: sys.exit(str(e))
    for name,ok in checks.items(): print("PASS" if ok else "REVIEW",name)
    print("Static manifest checks only. Build and visual tests remain outstanding.")
    sys.exit(0 if all(checks.values()) else 1)
