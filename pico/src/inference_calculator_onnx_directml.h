// inference_calculator_onnx_directml.h
//
// RECONSTRUCTED INTERFACE - NOT DECOMPILED SOURCE.
//
// The declarations below are not guessed. Each one is pinned to something the
// shipped binary states about itself, and the evidence is quoted inline:
//
//   [sym]  an MSVC mangled symbol in the export table of
//          handtracking/libhand_landmarker.dll (sha256 e54d580a...)
//   [str]  a literal string in the same DLL
//   [file] a __FILE__ path in the same DLL
//   [call] a call/conversion implied by the listed symbols; the shape of the
//          function body is a reconstruction, not a recovery
//
// What is *not* recoverable without a decompiler: the exact body, member
// layout, and the order of ONNX Runtime API calls. Treat this file as the
// contract PICO's calculator must satisfy, not as its source.

#pragma once

#include <memory>
#include <string>

#include "absl/status/statusor.h"
#include "mediapipe/calculators/tensor/inference_calculator.h"  // [file]
#include "mediapipe/framework/api2/node.h"
#include "mediapipe/framework/api2/port.h"
#include "mediapipe/framework/formats/tensor.h"

namespace mediapipe {
namespace api2 {

// [sym] .?AUInferenceCalculatorOnnxDirectml@api2@mediapipe@@
//       (note the ?AU = struct, i.e. this is a stateless node tag)
struct InferenceCalculatorOnnxDirectml
    : public Node<InferenceCalculatorOnnxDirectml, InferenceCalculator> {
  // [call] the tensor ports come straight from the InferenceCalculator
  //        contract, which is why the mp.* C API is unchanged:
  //   INPUT:  std::vector<Tensor>&  TENSORS
  //   OUTPUT: std::vector<Tensor>   TENSORS
  static constexpr Input<std::vector<Tensor>> kIn{"TENSORS"};
  static constexpr Output<std::vector<Tensor>> kOut{"TENSORS"};
};

// [sym] .?AVInferenceCalculatorOnnxDirectmlImpl@api2@mediapipe@@
//       [sym] NodeRegistrator<InferenceCalculatorOnnxDirectmlImpl>
//       [sym] RegisteredNode<InferenceCalculatorOnnxDirectmlImpl>
//       [sym] CalculatorBaseFactoryFor<InferenceCalculatorOnnxDirectmlImpl>
class InferenceCalculatorOnnxDirectmlImpl {
 public:
  absl::Status Open(CalculatorContext* cc);

  // [str] "InferenceCalculatorOnnxDirectml only supports float32 tensors."
  // [str] "InferenceCalculatorOnnxDirectml only supports float32 outputs."
  // [str] "InferenceCalculatorOnnxDirectml does not accept TFLite model side
  //       packets."
  // [str] "InferenceCalculatorOnnxDirectml requires an ONNX model path."
  absl::Status Process(CalculatorContext* cc);

 private:
  // [str] "Failed to create ONNX Runtime DirectML session: "
  // [str] "ONNX Runtime DirectML inference failed: "
  // [call] Ort::Session / Ort::SessionOptions, DirectML execution provider
  bool CreateSession(const std::string& model_path);

  // [str] "ONNX input tensor dimensions must be concrete."
  // [str] "ONNX output tensor dimensions must be concrete."
  // [str] "ONNX output tensor dimension is too large."
  // [call] the concrete-shape requirement is why this node cannot run the
  //        dynamic-batch path the TFLite delegate runner has
  absl::Status RunInference(const std::vector<Tensor>& in,
                            std::vector<Tensor>* out);

  std::string model_path_;  // from InferenceCalculatorOptions.onnx_model_path
};

// ---------------------------------------------------------------------------
// Registration names. Both strings exist in the DLL:
//   [str] "OnnxDirectml"              - the calculator/node name
//   [str] "mediapipe_onnx_directml"   - the delegate name handed to
//                                       BaseOptions.Delegate, i.e. how a task
//                                       file asks for this backend instead of
//                                       CPU/GPU/XNNPACK
// ---------------------------------------------------------------------------

}  // namespace api2
}  // namespace mediapipe
