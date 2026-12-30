"""Report development-only review deadlines using the checker from main."""
import json
import os
from pathlib import Path
import re
import subprocess

from release_channel import DEVELOP, REPOSITORY
from review_image import current_day, deadline_warnings


def development_policy():
    # Read only the policy as data. Never check out or execute development code.
    repo = f'repos/{REPOSITORY}'
    sha = subprocess.check_output(
        ['gh', 'api', f'{repo}/git/ref/heads/{DEVELOP}', '--jq', '.object.sha'],
        text=True).strip()
    if not re.fullmatch('[a-f0-9]{40}', sha):
        raise ValueError('Missing development commit')
    data = subprocess.check_output([
        'gh', 'api', f'{repo}/contents/docs/image-exceptions.json?ref={sha}',
        '-H', 'Accept: application/vnd.github.raw+json'])
    return sha, json.loads(data)


def additional_warnings(main, development, today):
    reported = deadline_warnings(main, today)
    return [row for row in deadline_warnings(development, today) if row not in reported]


def main():
    sha, policy = development_policy()
    rows = additional_warnings(json.loads(Path('docs/image-exceptions.json').read_bytes()),
                               policy, current_day())
    heading = f'Additional review deadlines for {DEVELOP} at {sha} ({len(rows)})'
    print(heading)
    messages = []
    for row in rows:
        label = '{id} ({package} {version})'.format(**row)
        if not re.fullmatch(r'[A-Za-z0-9._+() -]+', label):
            raise ValueError('Unexpected development finding label')
        message = f"{DEVELOP} {label} is due {row['deadline']} UTC."
        print('::warning::' + message)
        messages.append('- ' + message)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as output:
            print('\n### ' + heading, *messages, sep='\n', file=output)


if __name__ == '__main__':
    main()
