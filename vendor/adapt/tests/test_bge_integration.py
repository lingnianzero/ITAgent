import os
import unittest

import numpy as np

from embedding_encoder import BgeM3EmbeddingEncoder


@unittest.skipUnless(os.getenv("BGE_M3_INTEGRATION") == "1", "set BGE_M3_INTEGRATION=1 explicitly")
class BgeM3IntegrationTests(unittest.TestCase):
    def test_small_batch_is_finite_normalized_and_consistent(self):
        encoder = BgeM3EmbeddingEncoder()
        vectors = encoder.encode_queries([
            "番茄叶片发霉应该怎样控制？",
            "番茄果实底部发黑是什么原因？",
            "浇水不均会不会造成番茄裂口？",
        ])
        self.assertEqual(vectors.shape, (3, encoder.dimension))
        self.assertEqual(vectors.dtype, np.float32)
        self.assertTrue(np.isfinite(vectors).all())
        np.testing.assert_allclose(np.linalg.norm(vectors, axis=1), 1.0, atol=1e-5)


if __name__ == "__main__":
    unittest.main()
