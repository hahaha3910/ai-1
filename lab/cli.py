import argparse
import json

ROLES = {
    'coordinator': 'Define measurable goals and acceptance tests',
    'researcher': 'Compare existing code, APIs, licenses and alternatives',
    'developer': 'Build and test a prototype',
    'reviewer': 'Independently verify results and propose improvements',
}

def plan(topic):
    if not topic.strip():
        raise ValueError('Topic required')
    return {'topic': topic.strip(), 'status': 'OPEN', 'max_iterations': 3,
            'budget': 0, 'tasks': [{'role': r, 'instruction': t, 'status': 'OPEN'} for r,t in ROLES.items()]}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('topic')
    args = parser.parse_args()
    print(json.dumps(plan(args.topic), ensure_ascii=False, indent=2))

if __name__ == '__main__':
    main()
