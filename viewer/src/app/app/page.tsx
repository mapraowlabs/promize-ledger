import LocalApp from "../../viewer/app";

/**
 * The single page of the local viewer, exported as `app/index.html`.
 *
 * Routes under `/app/...` are handled in the browser by `LocalApp`, so this
 * one exported shell is what the engine serves for every extensionless app
 * route. That is what keeps route parity with the cloud app: the host and the
 * renderer differ, the paths do not.
 */
export default function Page() {
  return <LocalApp />;
}
