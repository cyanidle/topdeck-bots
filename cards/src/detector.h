#pragma once

#include <vector>

#include <opencv2/core.hpp>

#include "geometry.h"

namespace cardscan {

enum class DetectionSource { Lines, Contour };

struct Detection {
  Quad quad;  // ordered: top-left, top-right, bottom-right, bottom-left (source image coords)
  double area = 0.0;
  double aspect = 0.0;
  double score = 0.0;
  double support = 0.0;
  double borderStep = 0.0;
  DetectionSource source = DetectionSource::Lines;
  cv::Rect bbox;
};

struct DetectorParams {
  int workMaxSide = 1280;
  double minAreaFraction = 0.012;
  double minAspect = 0.35;
  double maxAspect = 1.05;
  double minSideFraction = 0.10;
  double minCornerAngleDeg = 55.0;
  int maxCandidates = 12;
  double cannyLow = 40.0;
  double cannyHigh = 140.0;
  bool useContourFallback = true;

  int minLineLength = 60;
  double lineAngleTolerance = 8.0;
  double lineMergeDistance = 12.0;
  double lineCannyLow = 25.0;
  double lineCannyHigh = 80.0;
  int maxLinesPerOrientation = 14;
  // A photo of a laid-out collection holds several cards at once, so the pair search keeps more
  // lines and more candidates and treats area as neutral (one big cross-card quad must not
  // outrank every real card). Card size comes from the repeating line lengths of the frame.
  int layoutMaxLinesPerOrientation = 26;
  int layoutMaxCandidates = 40;
  double layoutAspectMin = 0.55;
  double layoutAspectMax = 0.95;
  double layoutMinEdgeCoverage = 0.40;
  int layoutMinCoveredEdges = 2;
  // The frame's line lengths cut the long cross-card lines, so a gap may not exceed this share
  // of the frame's longer side when it is used to estimate the card size.
  double layoutMaxGapShare = 0.75;
  int layoutContourClosePx = 5;
  double layoutMinSidePx = 8.0;
  double layoutLineLengthCluster = 0.10;
  double layoutLineGapCluster = 0.08;
  double layoutQuadSizeMin = 0.75;
  double layoutQuadSizeMax = 1.30;
  // Grey-level rise from the card's black border to the frame behind it, measured after the quad
  // sides are snapped: below this a quad is a line combination, not a card.
  double layoutMinBorderStep = 15.0;
  // Sides are snapped to the black border by sliding them within this share of the card size.
  double layoutSnapRange = 0.06;
  double layoutSnapStep = 0.006;
  // Bands, as a share of the card side: the black border and the frame behind it.
  double layoutBorderBandLo = 0.008;
  double layoutBorderBandHi = 0.030;
  double layoutContentBandLo = 0.055;
  double layoutContentBandHi = 0.095;
  double layoutDedupIou = 0.75;
  double layoutDedupContainment = 0.92;
  // A contour of the frame sits a hair inside the card edge; growing it exposes the collector
  // line printed on that edge.
  double layoutContourExpand = 0.012;
  double layoutContourSizeMin = 0.80;
  double layoutContourSizeMax = 1.22;
  int layoutContourSizeGateFrom = 3;
  double layoutContourScoreBonus = 25.0;
  double linePerpendicularTolerance = 5.0;
  double minEdgeCoverage = 0.55;
  double edgeCoveredThreshold = 0.30;
  double cornerProximityDistance = 20.0;
  double minCornerProximity = 0.5;
  int minCoveredEdges = 3;
};

class CardDetector {
 public:
  CardDetector() = default;
  explicit CardDetector(DetectorParams p) : p_(p) {}

  std::vector<Detection> detect(const cv::Mat &bgr, cv::Mat *edgeDebug = nullptr,
                                std::vector<Quad> *rawQuads = nullptr) const;
  // Every card laid out in a still image: same line evidence, but the pairing is size-anchored
  // to the dominant card size of the frame instead of ranking candidates by area.
  std::vector<Detection> detectLayout(const cv::Mat &bgr, cv::Mat *edgeDebug = nullptr,
                                      std::vector<Quad> *rawQuads = nullptr) const;

  const DetectorParams &params() const { return p_; }

 private:
  DetectorParams p_;
};

}
