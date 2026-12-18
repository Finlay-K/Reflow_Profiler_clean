"""Start the local Reflow Profiler server and open the browser."""
import argparse
import webbrowser
from reflow.server import LocalServer


def main():
    p = argparse.ArgumentParser(description='Launch Reflow Profiler locally')
    p.add_argument('--no-browser', action='store_true', help='Do not open a browser automatically')
    p.add_argument('--port', type=int, default=0, help='Optional localhost port (default automatic)')
    args = p.parse_args()
    server = LocalServer(('127.0.0.1', args.port))
    url = f'http://127.0.0.1:{server.server_port}/'
    print(f'Reflow Profiler ready at {url}', flush=True)
    print('Press Ctrl+C to close the application. API keys are never saved.', flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

if __name__ == '__main__':
    main()
