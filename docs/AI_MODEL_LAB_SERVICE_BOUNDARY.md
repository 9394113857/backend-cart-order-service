# AI Model Lab — Cart and Order Service Boundary

**Status:** Scope clarification only. This document does not add cart/order endpoints or modify checkout behaviour.

The first AI Model Lab milestone is supervised image classification. It does not need the Cart/Order Service to create projects, upload training images, train models or predict image classes.

No cart, checkout, payment, order creation, cancellation, stock reservation or quantity restoration behaviour should be changed as part of the image-classification MVP.

If a later chatbot or ecommerce feature uses a trained model to initiate a cart/order operation:
- Use existing Cart/Order API contracts.
- Authenticate and authorize the acting user on the service.
- Validate product/order ownership and current state.
- Require explicit confirmation for consequential actions such as order placement or cancellation.
- Treat the service response as authoritative; a model prediction alone must never execute a transaction.

Existing cart/order tests and workflows should remain unchanged by the documentation-only AI Model Lab work.
