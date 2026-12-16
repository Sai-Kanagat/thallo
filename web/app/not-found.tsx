// Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
import Link from "next/link";

export default function NotFound() {
  return (
    <div className="state state-empty">
      <h2>Nothing here</h2>
      <p>This page does not exist, or it belongs to another business.</p>
      <Link className="button" href="/review">
        Back to the review deck
      </Link>
    </div>
  );
}
